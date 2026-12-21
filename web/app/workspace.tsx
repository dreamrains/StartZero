"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, enter, errorText, type PersonalFile, type Project, type Report, type ReportSummary, type Session,
  type Settings, type Source, type Turn } from "./api";
import { ComposerNotice, ConversationView, isRunning, Queue, stopReason, useConversation } from "./conversation";
import { DataSpace, DataSpaceList, PickPanel, SettingsPanel, SourcesPanel, SpaceTabs, UploadPanel, type Introduction, type Language,
  type SendMode, type Theme } from "./panels";
import { RenameSessionDialog, NewProjectDialog, orderedProjects, projectOrderKey, readProjectOrder, SessionList } from "./projects";
import { DeleteReportDialog, RenameReportDialog, ReportDetail, reportEntries, ReportsList, ReportsSideList } from "./reports";
import { Icon, IconButton, Modal, scrollByApp, toast, useMenu } from "./kit";
import { SourceProfile, SwapNote } from "./profile";

type Panel =
  | { kind: "settings" }
  | { kind: "project"; for?: string }
  | { kind: "upload"; session: string; replace?: Source; database?: boolean }
  | { kind: "sources"; session: string; ref: string }
  | { kind: "pick"; session: string };

const selectionKey = "kratos.session";
const themeKey = "kratos.theme";
const languageKey = "kratos.language";
const sendModeKey = "kratos.send-mode";

function remembered(key: string) {
  try { return localStorage.getItem(key); }
  catch { return null; }
}

function remember(key: string, value: string) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    // The current selection lives in React state when persistence is unavailable.
  }
}
const locator = (session: string) => `kratos.pending.${session}`;
const readPrefix = "kratos.read.";

/** The textarea follows its content up to a cap, then scrolls. */
function fitQuestion() {
  const field = document.getElementById("question");
  if (!(field instanceof HTMLTextAreaElement)) return;
  field.style.height = "auto";
  field.style.height = `${Math.min(field.scrollHeight, 200)}px`;
}

export function Workspace() {
  const [page, setPage] = useState<"chat" | "data">("chat");
  const [sessions, setSessions] = useState<Session[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  // The order the projects are shown in is the user's own arrangement, kept by this browser.
  const [projectOrder, setProjectOrder] = useState(readProjectOrder);
  function arrangeProjects(order: string[]) {
    try { localStorage.setItem(projectOrderKey, JSON.stringify(order)); }
    catch {
      // Without storage the order lasts for this page.
    }
    setProjectOrder(order);
  }
  const [session, setSession] = useState("");
  const [settings, setSettings] = useState<Settings>();
  const [files, setFiles] = useState<PersonalFile[]>();
  const [filesError, setFilesError] = useState<Error>();
  const [fileId, setFileId] = useState("");
  // The data space has two tabs. Like an open file, an open report is dropped when the space is left.
  const [spaceTab, setSpaceTab] = useState<"files" | "reports">("files");
  const [reportId, setReportId] = useState("");
  const [reports, setReports] = useState<ReportSummary[]>();
  const [reportsError, setReportsError] = useState<Error>();
  const [reportQuery, setReportQuery] = useState("");
  const [reportMatches, setReportMatches] = useState<ReportSummary[]>();
  const [renaming, setRenaming] = useState<Report>();
  const [removingReport, setRemovingReport] = useState<Report>();
  const [panel, setPanel] = useState<Panel>();
  const [connection, setConnection] = useState<"starting" | "connected" | "denied" | "offline">("starting");
  const [notice, setNotice] = useState<string | Error>("");
  const [readAnswers, setReadAnswers] = useState<Record<string, string>>({});
  const [version, setVersion] = useState(0);
  const [draft, setDraft] = useState("");
  // A replaced file leaves a note in the thread after the round that was last at the time. It lasts as long as
  // the page: the product keeps no record of what a version held before it was replaced. `name` is what stays
  // the same across a file's versions.
  const [swaps, setSwaps] = useState<{ session: string; name: string; after: string; previous: Source; source: Source }[]>([]);
  const [removing, setRemoving] = useState<{ project: Project; command: string }>();
  const [naming, setNaming] = useState<Session>();
  const [deleting, setDeleting] = useState<Session>();
  const [deleteBusy, setDeleteBusy] = useState(false);
  const forkPending = useRef(false);
  const forkCommands = useRef(new Map<string, string>());
  const projectSessionCommands = useRef(new Map<string, string>());
  const moveCommands = useRef(new Map<string, string>());
  const [submitting, setSubmitting] = useState(false);
  const [search, setSearch] = useState(false);
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [theme, setTheme] = useState<Theme>("system");
  const [language, setLanguage] = useState<Language>("system");
  const [sendMode, setSendMode] = useState<SendMode>("supplement");
  const [locale, setLocale] = useState("zh");
  const [process, setProcess] = useState<Record<string, boolean>>({});
  const [dismissedNotice, setDismissedNotice] = useState("");
  const thread = useRef<HTMLDivElement>(null);
  const targetAnswer = useRef("");
  const initializedThread = useRef("");
  const opening = useRef<Promise<string> | null>(null);
  const introduction = useRef<{ command: string; session: string } | null>(null);
  const questionBox = useRef<HTMLTextAreaElement>(null);
  const pendingInput = useRef<{ id: string; session: string; attempt: string; text: string } | null>(null);
  const menu = useMenu();
  const t = (zh: string, en: string) => locale === "zh" ? zh : en;
  const failure = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.code === "access_denied") {
      setConnection("denied");
      setPanel(undefined);
      return;
    }
    if (error instanceof TypeError) { setConnection("offline"); return; }
    setNotice(error instanceof Error ? error : String(error));
  }, []);
  const { data: conversation, updateAnswer, statusPending } = useConversation(
    connection === "connected" || connection === "offline" ? session : "", connection === "connected", version, failure);
  const activeTurn = conversation?.turns.find(turn => isRunning(turn) && turn.state !== "queued");
  const refresh = useCallback(() => setVersion(value => value + 1), []);

  const connect = useCallback(async () => {
    try {
      await enter();
      const [initialSettings, list, projectList] = await Promise.all([api.settings(), api.sessions(), api.projects()]);
      const params = new URLSearchParams(location.search);
      const saved = params.get("session_id") || remembered(selectionKey) || "";
      targetAnswer.current = params.get("answer_id") || "";
      setSession(current => list.some(item => item.session_id === current) ? current :
        list.find(item => item.session_id === saved)?.session_id || "");
      if (saved && !list.some(item => item.session_id === saved)) setNotice(new ApiError(404, "session_unavailable", "", ""));
      setSessions(list);
      setProjects(projectList);
      setSettings(initialSettings);
      setConnection("connected");
    } catch (error) { failure(error); }
  }, [failure]);

  useEffect(() => {
    const storedTheme = remembered(themeKey);
    if (storedTheme === "light" || storedTheme === "dark") setTheme(storedTheme);
    const storedLanguage = remembered(languageKey);
    if (storedLanguage === "zh" || storedLanguage === "en") setLanguage(storedLanguage);
    if (remembered(sendModeKey) === "queue") setSendMode("queue");
    const reenter = () => {
      if (!new URLSearchParams(location.hash.slice(1)).has("entry")) return;
      setConnection("starting");
      void connect();
    };
    window.addEventListener("hashchange", reenter);
    void connect();
    return () => window.removeEventListener("hashchange", reenter);
  }, [connect]);
  useEffect(() => {
    const dark = matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.theme = theme === "system" ? (dark.matches ? "dark" : "light") : theme;
    };
    apply();
    dark.addEventListener("change", apply);
    return () => dark.removeEventListener("change", apply);
  }, [theme]);
  useEffect(() => {
    const chosen = language === "system" ?
      (navigator.languages.find(value => /^(zh|en)(-|$)/i.test(value))?.toLowerCase().startsWith("zh") ? "zh" : "en") : language;
    setLocale(chosen);
    document.documentElement.lang = chosen === "zh" ? "zh-CN" : "en";
  }, [language]);
  useEffect(() => {
    if (connection !== "offline") return;
    const timer = setInterval(() => void connect(), 1800);
    return () => clearInterval(timer);
  }, [connection, connect]);
  useEffect(() => {
    if (page !== "data" || connection !== "connected") return;
    let active = true;
    setFilesError(undefined);
    setReportsError(undefined);
    api.personal().then(list => { if (active) setFiles(list); }).catch(error => {
      if (!active) return;
      setFilesError(error);
      if (error instanceof ApiError && error.code === "access_denied") failure(error);
    });
    api.reports("").then(list => { if (active) setReports(list); }).catch(error => {
      if (!active) return;
      setReportsError(error);
      if (error instanceof ApiError && error.code === "access_denied") failure(error);
    });
    return () => { active = false; };
  }, [page, connection, failure, version]);
  // The report search runs where the reports are kept, so it finds what a title search there finds.
  useEffect(() => {
    const trimmed = reportQuery.trim();
    if (!trimmed) { setReportMatches(undefined); return; }
    let active = true;
    const timer = setTimeout(() => {
      api.reports(trimmed).then(list => { if (active) setReportMatches(list); }).catch(error => {
        if (active) setReportsError(error);
      });
    }, 200);
    return () => { active = false; clearTimeout(timer); };
  }, [reportQuery, version]);
  useEffect(() => {
    if (!session || !conversation || !thread.current || initializedThread.current === session) return;
    const wanted = targetAnswer.current;
    // A chat opened to see one of its rounds brings that round into view once it is there.
    const aimed = targetReveal.current;
    if (aimed && conversation.turns.some(turn => turn.attempt_id === aimed.attempt)) {
      reveal(aimed.attempt, aimed.selector);
      targetReveal.current = undefined;
    } else if (wanted) {
      const element = document.getElementById(wanted);
      if (element) scrollByApp(() => element.scrollIntoView({ block: "start" }));
      else setNotice(new ApiError(404, "answer_unavailable", "", ""));
      targetAnswer.current = "";
    } else scrollByApp(() => { if (thread.current) thread.current.scrollTop = thread.current.scrollHeight; });
    initializedThread.current = session;
  }, [session, conversation]);
  useEffect(() => {
    if (connection !== "connected") return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const current = await api.sessions();
        if (active) setSessions(current);
      } catch (error) { if (active) failure(error); }
      if (active) timer = setTimeout(poll, 1800);
    }
    timer = setTimeout(poll, 1800);
    return () => { active = false; clearTimeout(timer); };
  }, [connection, failure]);
  useEffect(() => {
    function readInAnotherWindow(event: StorageEvent) {
      if (event.key === projectOrderKey) { setProjectOrder(readProjectOrder()); return; }
      if (!event.key?.startsWith(readPrefix)) return;
      const identity = event.key.slice(readPrefix.length);
      setReadAnswers(values => ({ ...values, [identity]: event.newValue ?? "" }));
    }
    window.addEventListener("storage", readInAnotherWindow);
    return () => window.removeEventListener("storage", readInAnotherWindow);
  }, []);
  // A round elsewhere that comes to wait for the user, or fails, is said once, as it happens: a toast that leads
  // to the card or the failed round. The row keeps a mark for as long as the round is in that state.
  const knownAttention = useRef<Record<string, string | null>>({});
  const reminded = useRef(new Set<string>());
  const listed = useRef(false);
  const targetReveal = useRef<{ attempt: string; selector: string } | undefined>(undefined);
  function locate(item: Session, selector: string) {
    const attempt = item.attention_id;
    if (!attempt) return;
    if (session === item.session_id && page === "chat" && conversation?.turns.some(turn => turn.attempt_id === attempt)) {
      setPanel(undefined);
      reveal(attempt, selector);
      return;
    }
    select(item.session_id);
    targetReveal.current = { attempt, selector };
  }
  useEffect(() => {
    if (!sessions.length) return;
    // The first list only records what is already so. A chat that appears later already waiting or failed got
    // that way while the page was open, so it is reminded like any other change.
    const first = !listed.current;
    listed.current = true;
    for (const item of sessions) {
      const before = knownAttention.current[item.session_id];
      knownAttention.current[item.session_id] = item.attention_id ?? null;
      // A chat the user is looking at speaks for itself.
      if ((first && before === undefined) || !item.attention_id || before === item.attention_id ||
        reminded.current.has(item.attention_id) || (item.session_id === session && page === "chat")) continue;
      reminded.current.add(item.attention_id);
      const name = item.title || t("新会话", "New session");
      // Each reminder waits for a dialog in use to close, as the design says, and leads to where it happened.
      const go = (label: string, selector: string) => ({ hold: true, action: { label, run: () => locate(item, selector) } });
      if (item.attention_state === "awaiting_confirmation") {
        toast(t(`「${name}」等待你确认`, `“${name}” is waiting for you`), { icon: "clock",
          ...go(t("转到确认卡", "Go to confirmation"), ".sk-ask") });
      } else if (item.attention_state === "failed") {
        // Why it failed is kept with the round, not in the list of chats.
        const attempt = item.attention_id;
        api.turns(item.session_id).then(turns => {
          const reason = stopReason(turns.find(turn => turn.attempt_id === attempt)?.stop_reason ?? null, t) || t("未知原因", "Unknown reason");
          toast(t(`「${name}」分析失败：${reason}`, `“${name}” failed: ${reason}`), { icon: "alert",
            ...go(t("查看结果", "View result"), ".sk-run") });
        }, () => {
          toast(t(`「${name}」分析失败`, `“${name}” failed`), { icon: "alert",
            ...go(t("查看结果", "View result"), ".sk-run") });
        });
      }
    }
  }, [sessions]);
  const latest = sessions.find(item => item.session_id === session)?.latest_answer_id;
  const visibleAnswer = latest ? conversation?.answers.get(latest) : undefined;
  useEffect(() => {
    if (!latest || !visibleAnswer || page !== "chat" || panel || connection !== "connected") return;
    const scroll = thread.current;
    const answer = document.getElementById(latest);
    if (!scroll || !answer) return;
    const observer = new IntersectionObserver(entries => {
      if (document.visibilityState !== "visible" || !entries.some(entry => entry.intersectionRatio > 0)) return;
      remember(readPrefix + session, latest);
      setReadAnswers(known => known[session] === latest ? known : { ...known, [session]: latest });
      observer.disconnect();
    }, { root: scroll });
    const observe = () => { observer.unobserve(answer); observer.observe(answer); };
    observe();
    document.addEventListener("visibilitychange", observe);
    return () => { observer.disconnect(); document.removeEventListener("visibilitychange", observe); };
  }, [session, latest, visibleAnswer, page, panel, connection]);
  useEffect(() => {
    if (session && conversation) {
      const pending = sessionStorage.getItem(locator(session));
      if (pending && conversation.turns.some(turn => turn.request_id === pending)) {
        sessionStorage.removeItem(locator(session));
      }
    }
  }, [session, conversation]);
  useEffect(() => { fitQuestion(); }, [draft, session]);

  // Leaving the data space drops the open file and report, so coming back starts from a list.
  function openChats() {
    setPage("chat");
    setFileId("");
    setReportId("");
  }
  // The rail's button lands on the files; the reports tab is kept only while the user stays in the data space.
  function openSpace() {
    setPage("data");
    setSpaceTab("files");
    setFileId("");
    setReportId("");
  }
  function openReports() {
    setPage("data");
    setSpaceTab("reports");
    setReportId("");
  }
  function select(id: string) {
    setSession(id);
    openChats();
    setNotice("");
    initializedThread.current = "";
    remember(selectionKey, id);
    const url = new URL(location.href);
    url.searchParams.delete("answer_id");
    url.searchParams.delete("session_id");
    history.replaceState(null, "", url);
  }
  /** Opens the chat of a report's source answer and brings that answer into view. */
  function openAnswer(id: string, answer: string) {
    select(id);
    targetAnswer.current = answer;
  }

  async function ensureSession() {
    if (session) return session;
    if (!opening.current) {
      opening.current = api.newSession().then(async result => {
        select(result.session_id);
        setSessions(await api.sessions());
        return result.session_id;
      }).finally(() => { opening.current = null; });
    }
    return opening.current;
  }

  async function loadProjects() {
    try {
      const [updatedProjects, updatedSessions] = await Promise.all([api.projects(), api.sessions()]);
      setProjects(updatedProjects);
      setSessions(updatedSessions);
    } catch (error) { failure(error); }
  }

  async function newProjectSession(project: string) {
    if (opening.current || connection !== "connected") return;
    const command = projectSessionCommands.current.get(project) || crypto.randomUUID();
    projectSessionCommands.current.set(project, command);
    const creation = api.newSession(project, command).then(result => result.session_id);
    opening.current = creation;
    try {
      const id = await creation;
      projectSessionCommands.current.delete(project);
      setDraft("");
      select(id);
      // The new chat is ready for a question, as after 「新会话」.
      questionBox.current?.focus();
      await loadProjects();
    } catch (error) { failure(error); }
    finally { opening.current = null; }
  }

  async function moveSession(target: Session, projectId: string | null) {
    if (connection !== "connected") return;
    const key = `${target.session_id}/${target.project_id ?? ""}/${projectId ?? ""}`;
    const command = moveCommands.current.get(key) || crypto.randomUUID();
    moveCommands.current.set(key, command);
    try {
      await api.assignProject(target.session_id, command, projectId, target.project_id);
      moveCommands.current.delete(key);
      const name = projectId ? projects.find(item => item.project_id === projectId)?.name : "";
      toast(t(`已移入${name ? `「${name}」` : "无项目会话"}`, `Moved to ${name ? `“${name}”` : "no project"}`), { icon: "check-c" });
      await loadProjects();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) { moveCommands.current.delete(key); void loadProjects(); }
      failure(error);
    }
  }

  async function projectCreated(project: Project, moved?: Session) {
    if (moved) await moveSession(moved, project.project_id);
    else toast(t(`已创建项目「${project.name}」`, `Project “${project.name}” created`), { icon: "check-c" });
    await loadProjects();
  }

  async function branch(parent: string, turn: Turn, includeAnswer: boolean, text?: string) {
    if (!turn.answer_id || forkPending.current) return;
    forkPending.current = true;
    const key = `${parent}/${turn.answer_id}/${includeAnswer}`;
    const command = forkCommands.current.get(key) || crypto.randomUUID();
    forkCommands.current.set(key, command);
    try {
      const result = await api.forkSession(parent, command, turn.answer_id, includeAnswer);
      forkCommands.current.delete(key);
      select(result.session_id);
      setDraft(includeAnswer ? "" : text ?? turn.question);
      await loadProjects();
      if (!includeAnswer) document.getElementById("question")?.focus();
    } catch (error) { failure(error); }
    finally { forkPending.current = false; }
  }

  async function removeProject() {
    if (!removing || deleteBusy) return;
    setDeleteBusy(true);
    const { project } = removing;
    // Counted before the project is gone from the list: the notice says how many chats moved out of it
    const moved = sessions.filter(row => row.project_id === project.project_id).length;
    try {
      await api.removeProject(project.project_id, removing.command);
      setRemoving(undefined);
      await loadProjects();
      toast(moved === 1 ? t(`已移除项目「${project.name}」，1 个会话改为无项目会话`, `Project “${project.name}” removed; its chat moved out of projects`)
        : moved > 1 ? t(`已移除项目「${project.name}」，${moved} 个会话改为无项目会话`, `Project “${project.name}” removed; ${moved} chats moved out of projects`)
        : t(`已移除项目「${project.name}」`, `Project “${project.name}” removed`), { icon: "check-c" });
    } catch (error) { failure(error); }
    finally { setDeleteBusy(false); }
  }

  async function removeSession() {
    if (!deleting || deleteBusy) return;
    setDeleteBusy(true);
    try {
      await api.deleteSession(deleting.session_id);
      if (session === deleting.session_id) { select(""); setDraft(""); }
      toast(t("已删除会话", "Chat deleted"), { icon: "check-c" });
      setDeleting(undefined);
      await loadProjects();
    } catch (error) { failure(error); }
    finally { setDeleteBusy(false); }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (submitting || !draft.trim() || connection !== "connected" || !settings?.configured) return;
    setSubmitting(true);
    setNotice("");
    const previous = pendingInput.current;
    const retry = previous?.session === session && previous.text === draft ? previous : null;
    if (retry || (sendMode === "supplement" && activeTurn)) {
      const input = retry || { id: crypto.randomUUID(), session, attempt: activeTurn!.attempt_id, text: draft };
      pendingInput.current = input;
      try {
        await api.supplement(input.session, input.attempt, input.id, input.text);
        pendingInput.current = null;
        setDraft(currentDraft => currentDraft === input.text ? "" : currentDraft);
        toast(t("已补充到当前分析", "Added to the current analysis"), { icon: "check-c" });
        refresh();
      } catch (error) {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) pendingInput.current = null;
        failure(error);
      } finally { setSubmitting(false); }
      return;
    }
    try {
      if (await ask(draft)) setDraft("");
    } catch (error) { failure(error); }
    finally { setSubmitting(false); }
  }

  /** Sends a question as a new round. A stored request id lets a lost reply be read back instead of sent twice;
   *  nothing is sent when that earlier request turns up, and the caller keeps its draft. */
  async function ask(question: string) {
    const requestId = `req_${crypto.randomUUID()}`;
    performance.mark(`startzero:${requestId}:click`);
    const id = await ensureSession();
    const pending = sessionStorage.getItem(locator(id));
    if (pending) {
      try {
        await api.request(pending);
        sessionStorage.removeItem(locator(id));
        refresh();
        setNotice(t("上一条问题已找到，请检查后再发送。", "The preceding request was found. Check it before sending again."));
        return false;
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 404) throw error;
      }
    }
    sessionStorage.setItem(locator(id), requestId);
    try {
      await api.ask(id, requestId, question);
      performance.mark(`startzero:${requestId}:accepted`);
    } catch (error) {
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
        sessionStorage.removeItem(locator(id));
        throw error;
      }
      await api.request(requestId);
    }
    sessionStorage.removeItem(locator(id));
    initializedThread.current = "";
    refresh();
    setSessions(await api.sessions());
    return true;
  }

  /** 「重新分析」 asks the question of a failed round again as a new round; the draft stays as typed. */
  async function redo(turn: Turn) {
    if (submitting || connection !== "connected" || !settings?.configured) return;
    setSubmitting(true);
    setNotice("");
    try { await ask(turn.question); }
    catch (error) { failure(error); }
    finally { setSubmitting(false); }
  }

  /** Brings one part of a round into view; that round's process timeline opens when it is the target. */
  function reveal(id: string, selector: string) {
    if (selector === ".sk-process") setProcess(state => ({ ...state, [id]: true }));
    document.getElementById(id)?.querySelector(selector)?.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  // A SQLite database is connected by importing its file, which is what the upload dialog does for that file type.
  async function addFile(database = false) {
    if (connection !== "connected") return;
    try { setPanel({ kind: "upload", session: await ensureSession(), database }); }
    catch (error) { failure(error); }
  }

  async function addFromSpace() {
    if (connection !== "connected") return;
    try { setPanel({ kind: "pick", session: await ensureSession() }); }
    catch (error) { failure(error); }
  }

  /** Binds a saved file version to a chat; without a target, a new chat is created for it. */
  async function introduceFile(selection: Introduction) {
    let id = selection.target;
    if (!id) {
      if (introduction.current?.command !== selection.command) {
        introduction.current = { command: selection.command, session: (await api.newSession()).session_id };
      }
      id = introduction.current.session;
    }
    const result = await api.introduce(id, selection.command, selection.file, selection.version, selection.worksheet);
    if (!result.readable) throw new Error(t("该绑定当前不可读", "This binding is no longer readable"));
    await loadProjects();
    select(id);
    refresh();
    toast(t("已加入会话", "Added to the chat"), { icon: "check-c" });
    setPanel(result.overview ? undefined : { kind: "sources", session: id, ref: result.ref });
    introduction.current = null;
  }

  const current = sessions.find(item => item.session_id === session);
  const currentProject = projects.find(project => project.project_id === current?.project_id);
  const title = current?.title || t("新会话", "New chat");
  const sources = conversation?.sources || [];
  const queued = conversation?.turns.filter(turn => turn.state === "queued")
    .sort((a, b) => (a.queue_position ?? Infinity) - (b.queue_position ?? Infinity)) || [];
  const noConnection = ["starting", "denied"].includes(connection);
  const disabled = connection !== "connected" || !settings?.configured || submitting || !draft.trim();
  const sessionRows = sessions.filter(item => (item.title || t("新会话", "New session")).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  const close = () => setPanel(undefined);
  function changeSendMode(mode: SendMode) {
    setSendMode(mode);
    remember(sendModeKey, mode);
  }

  /* ---------- menus ---------- */
  const plusMenu = (anchor: HTMLElement) => menu.open(anchor, [
    { label: t("上传文件", "Upload file"), icon: "upload", onSelect: () => void addFile() },
    { label: t("从数据空间添加", "Add from data space"), icon: "folder", onSelect: () => void addFromSpace() },
    { label: t("连接 SQLite 数据库", "Connect SQLite database"), icon: "db", onSelect: () => void addFile(true) },
  ], "start");
  const moveMenu = (target: Session, anchor: HTMLElement) => menu.open(anchor, [
    { label: t("移入项目", "Move to project"), heading: true },
    ...orderedProjects(projects, projectOrder).map(project => ({ label: project.name, checked: project.project_id === target.project_id,
      onSelect: () => void moveSession(target, project.project_id) })),
    { label: t("无项目", "No project"), checked: !target.project_id, onSelect: () => void moveSession(target, null) },
    "separator" as const,
    { label: t("新建项目…", "New project…"), onSelect: () => setPanel({ kind: "project", for: target.session_id }) },
  ]);
  const sessionMenu = (target: Session, anchor: HTMLElement) => menu.open(anchor, [
    { label: t("重命名", "Rename"), icon: "pencil", onSelect: () => setNaming(target) },
    { label: t("移入项目", "Move to project"), icon: "folder", onSelect: () => moveMenu(target, anchor) },
    "separator",
    { label: t("删除", "Delete"), icon: "trash", danger: true, onSelect: () => setDeleting(target) },
  ]);
  const removingCount = removing ? sessions.filter(row => row.project_id === removing.project.project_id).length : 0;
  const projectMenu = (project: Project, anchor: HTMLElement) => menu.open(anchor, [
    { label: t("新建会话", "New chat"), icon: "new", onSelect: () => void newProjectSession(project.project_id) },
    "separator",
    { label: t("新建项目…", "New project…"), icon: "plus", onSelect: () => setPanel({ kind: "project" }) },
    "separator",
    { label: t("移除项目", "Remove project"), icon: "trash", danger: true,
      onSelect: () => setRemoving({ project, command: crypto.randomUUID() }) },
  ]);
  const modeMenu = (anchor: HTMLElement) => menu.open(anchor, [
    { label: t("运行中发送时", "When sending during a run"), heading: true },
    { label: t("补充当前分析", "Add to current analysis"), checked: sendMode === "supplement", onSelect: () => changeSendMode("supplement") },
    { label: t("排到下一轮", "Queue for next round"), checked: sendMode === "queue", onSelect: () => changeSendMode("queue") },
  ]);
  // Starting a chat hands over to the composer, as Codex does: the button keeps no focus, and typing can begin at once.
  const newChat = () => { setDraft(""); select(""); questionBox.current?.focus(); };

  return <main className={`sk-app sk-scope${collapsed ? " is-collapsed" : ""}`}>
      <nav className="sk-rail" aria-label={t("工作区", "Workspace")}>
        <div className="sk-logo"><Icon name="logo" /></div>
        {collapsed && <IconButton className="sk-rail__btn" icon="panel" label={t("展开侧栏", "Expand sidebar")}
          action={() => setCollapsed(false)} />}
        <IconButton className="sk-rail__btn" icon="home" label={t("会话", "Conversations")} active={page === "chat"}
          action={openChats} />
        <IconButton className="sk-rail__btn" icon="folder" label={t("数据空间", "Data space")} active={page === "data"}
          action={openSpace} />
        <div className="sk-rail__spacer" />
        <IconButton className="sk-rail__btn" icon="settings" label={t("设置", "Settings")}
          action={() => setPanel({ kind: "settings" })} />
      </nav>
      {page === "chat" ? <aside className="sk-list" aria-label={t("会话列表", "Session list")}>
        <div className="sk-list__head"><div className="sk-list__brand">StartZero</div>
          <IconButton icon="search" label={t("搜索会话", "Search chats")} expanded={search} action={() => {
            if (search) setQuery("");
            setSearch(!search);
          }} />
          <IconButton icon="panel" label={t("收起侧栏", "Collapse sidebar")} action={() => setCollapsed(true)} />
        </div>
        <div className="sz-list-actions">
          <button type="button" className="sk-new" onClick={newChat}><Icon name="new" />{t("新会话", "New session")}</button>
        </div>
        {search && <div className="sk-search--side"><Icon name="search" />
          <input className="sk-input" aria-label={t("搜索会话", "Search chats")} placeholder={t("搜索会话", "Search chats")}
            value={query} onChange={event => setQuery(event.target.value)} /></div>}
        {!noConnection && <SessionList projects={projects} order={projectOrder} arrange={arrangeProjects} sessions={sessionRows}
            current={session} select={select}
            create={project => void newProjectSession(project)} newChat={newChat}
            newProject={() => setPanel({ kind: "project" })} searching={Boolean(query)}
            projectMenu={projectMenu} menu={sessionMenu}
            unread={item => Boolean(item.latest_answer_id &&
              item.latest_answer_id !== (readAnswers[item.session_id] ?? remembered(readPrefix + item.session_id)))} t={t} />}
      </aside> : <aside className="sk-list" aria-label={t("数据空间", "Data space")}>
        <div className="sk-list__head"><div className="sk-list__brand">{t("数据空间", "Data space")}</div>
          <IconButton icon="upload" label={t("上传文件", "Upload file")} action={() => void addFile()} />
          <IconButton icon="panel" label={t("收起侧栏", "Collapse sidebar")} action={() => setCollapsed(true)} />
        </div>
        <SpaceTabs tab={spaceTab} files={files?.length ?? 0} reports={reports?.length ?? 0} t={t}
          select={tab => { setSpaceTab(tab); setReportId(""); }} />
        <div className="sk-list__body">{spaceTab === "reports" ?
          <ReportsSideList rows={reports} current={reportId} select={setReportId} t={t} /> :
          <DataSpaceList files={files} fileId={fileId} select={setFileId} t={t} />}</div>
      </aside>}
      <section className="sk-canvas">
        {noConnection ? <div className="sk-state" role="status">
          <span className="sk-state__icon"><Icon name={connection === "denied" ? "lock" : "loader"} className={connection === "denied" ? "" : "sk-spin"} /></span>
          <span className="sk-state__title">{connection === "denied" ? t("请从当前本机启动入口进入", "Open the current desktop entry") :
            t("正在连接本机应用", "Connecting to the local app")}</span>
          {connection === "denied" && <button type="button" className="sk-btn sk-btn--secondary" onClick={() => void connect()}>
            {t("重新连接", "Reconnect")}</button>}
        </div> : <>
          {(connection === "offline" || statusPending) && <div className="sk-banner" role="status"><Icon name="offline" />
            <span>{statusPending ? t("暂时无法确认运行结果，正在重新查询。", "The result is unconfirmed. Checking again.") :
              t("连接已断开，正在重连。", "Disconnected. Reconnecting.")}</span>
            <span>{t("恢复后会显示最新状态，不会重复提交。", "The latest state will appear once restored; nothing is submitted twice.")}</span></div>}
          {notice && <div className="sk-banner sk-banner--err" role="status"><Icon name="alert" />
            <span>{typeof notice === "string" ? notice : errorText(notice, t)}</span>
            <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => setNotice("")}>{t("知道了", "Dismiss")}</button></div>}
          {page === "data" ? (spaceTab !== "reports" ? <DataSpace t={t} upload={() => void addFile()} files={files} loadError={filesError}
            fileId={fileId} select={setFileId} sessions={sessions} projects={projects} current={session} changed={refresh}
            introduce={introduceFile} /> : reportId ? <ReportDetail key={reportId} id={reportId} sessions={sessions} projects={projects}
            revision={version} t={t} back={() => setReportId("")} openAnswer={openAnswer}
            rename={report => setRenaming(report)} remove={report => setRemovingReport(report)} /> :
            <ReportsList rows={reportQuery.trim() ? reportMatches : reports} total={reports?.length ?? 0} query={reportQuery}
              search={setReportQuery} sessions={sessions} projects={projects} error={reportsError} retry={refresh}
              select={setReportId} open={row => openAnswer(row.session_id, row.answer_id)} t={t}
              menu={(row, anchor) => menu.open(anchor, reportEntries(row, t, {
                rename: () => void api.report(row.report_id).then(setRenaming, failure),
                remove: () => void api.report(row.report_id).then(setRemovingReport, failure) }))} />) : <>
            {!settings?.configured && <div className="sk-banner" role="status"><Icon name="alert" />
              <span>{t("尚未连接模型。先在「模型连接」里测试并保存连接。", "No model connected. Test and save a connection under “Model connection” first.")}</span>
              <button type="button" className="sk-btn sk-btn--secondary sk-btn--sm" onClick={() => setPanel({ kind: "settings" })}>
                {t("打开设置", "Open settings")}</button></div>}
            <header className="sk-head">
              {currentProject && <><span>{currentProject.name}</span><span className="sk-sep">/</span></>}
              <span className="sk-head__title">{title}</span><span className="sk-spacer" />
              {session && sources.length > 0 && <button type="button" className="sk-chip sk-chip--btn"
                onClick={() => setPanel({ kind: "sources", session, ref: "" })}>
                <Icon name="paperclip" />{t(`${sources.length} 个来源`, sources.length === 1 ? "1 source" : `${sources.length} sources`)}</button>}
              {current && <IconButton icon="more" label={t("更多", "More")} action={button => sessionMenu(current, button)} />}
            </header>
            <div className="sk-scroll" ref={thread}><div className={`sk-col${conversation?.turns.length ? "" : " sk-empty"}`}>
              {/* What each file holds sits at the start of the thread, so it scrolls with the conversation. */}
              <div className="sz-profiles">{sources.map(source => source.readable && source.overview &&
                <SourceProfile key={source.ref} session={session} source={source} revision={version} t={t} />)}</div>
              {conversation?.turns.length ? <ConversationView data={conversation} t={t} refresh={refresh} failure={failure}
                updateAnswer={updateAnswer} process={process}
                toggleProcess={attempt => setProcess(state => ({ ...state, [attempt]: !state[attempt] }))}
                onBranch={(parent, turn, includeAnswer) => void branch(parent, turn, includeAnswer)}
                onEdit={(parent, turn, text) => void branch(parent, turn, false, text)}
                onCopy={text => {
                  void navigator.clipboard?.writeText(text);
                  toast(t("已复制", "Copied"), { icon: "check-c" });
                }}
                onRetrieve={text => setDraft(currentDraft => currentDraft ? `${currentDraft}\n${text}` : text)}
                openReports={openReports}
                notes={swaps.filter(swap => swap.session === session).map((swap, index) => ({ key: `${swap.name}|${swap.after}|${index}`,
                  after: swap.after, node: <SwapNote previous={swap.previous} source={swap.source} t={t} /> }))} /> :
                <>{swaps.filter(swap => swap.session === session).map((swap, index) =>
                  <div className="sz-swaps" key={`${swap.name}|${index}`}>
                    <SwapNote previous={swap.previous} source={swap.source} t={t} /></div>)}
                  <div className="sk-empty__mark"><Icon name="logo" /></div>
                  <div className="sk-empty__title">{t("想先看这批数据的什么？", "What do you want to see in this data?")}</div>
                  <div className="sk-empty__desc">{t("上传文件，或直接从数据空间选择已保存的来源。", "Upload a file, or pick a saved source from the data space.")}</div>
                  <div className="sk-suggest">
                    <button type="button" className="sk-suggest__btn" onClick={() => void addFile()}><Icon name="upload" />
                      {t("上传 Excel 或 CSV", "Upload Excel or CSV")}</button>
                    <button type="button" className="sk-suggest__btn" onClick={() => void addFromSpace()}><Icon name="folder" />
                      {t("从数据空间选择", "Choose from data space")}</button>
                    <button type="button" className="sk-suggest__btn" onClick={() => {
                      setDraft(t("同比怎么算？", "How is year-over-year growth computed?"));
                      questionBox.current?.focus();
                    }}><Icon name="help" />{t("同比怎么算", "How is YoY growth computed")}</button>
                  </div></>}
            </div></div>
            <form className="sk-compose-wrap" onSubmit={event => void submit(event)}>
              <div className="sk-compose-inner">{session && conversation &&
                <ComposerNotice data={conversation} t={t} busy={submitting} dismissed={dismissedNotice}
                  onDismiss={setDismissedNotice} redo={turn => void redo(turn)} reveal={reveal} />}
                <div className="sk-compose-card">
                {session && conversation && <Queue key={session} session={session} turns={queued} refresh={refresh} failure={failure} t={t} />}
                <div className="sk-composer">
                  <textarea id="question" ref={questionBox} className="sk-composer__text" rows={1} aria-label={t("消息", "Message")}
                    placeholder={t("给 StartZero 发消息", "Message StartZero")} value={draft}
                    onChange={event => { setDraft(event.target.value); fitQuestion(); }} onKeyDown={event => {
                      if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                        event.preventDefault();
                        event.currentTarget.form?.requestSubmit();
                      }
                    }} />
                  <div className="sk-composer__bar">
                    <IconButton icon="plus" label={t("添加附件或来源", "Add attachment or source")} action={plusMenu} />
                    {sources.slice(0, 4).map(source => <button type="button" className="sk-srcchip" key={source.ref}
                      aria-label={`${source.name} v${source.version}`} data-tip={t("查看来源", "Source details")}
                      onClick={() => setPanel({ kind: "sources", session, ref: source.ref })}>
                      <Icon name={/\.(sqlite3?|db)$/i.test(source.filename) ? "db" : /\.(csv|tsv|txt)$/i.test(source.filename) ? "file-text" : "file-grid"} />
                      <b>{source.name}</b>· v{source.version}</button>)}
                    {sources.length > 4 && <span className="sk-chip">+{sources.length - 4}</span>}
                    <span className="sk-spacer" />
                    {activeTurn && <button type="button" className="sk-mode" aria-haspopup="menu"
                      onClick={event => modeMenu(event.currentTarget)}>
                      {sendMode === "supplement" ? t("补充当前分析", "Add to current analysis") : t("排到下一轮", "Queue for next round")}
                      <Icon name="chev-d" /></button>}
                    <button id="send" type="submit" className={`sk-send${disabled ? " is-off" : ""}`} disabled={disabled}
                      aria-label={t("发送", "Send")} data-tip={!settings?.configured ? t("尚未配置模型", "Model not configured") :
                        !draft.trim() ? t("先输入内容", "Type something first") : activeTurn && sendMode === "supplement" ?
                          t("发送，补充到当前轮", "Send, add to current round") : t("发送", "Send")}><Icon name="up" /></button>
                  </div>
                </div>
              </div></div>
            </form>
          </>}
        </>}
      </section>
      {panel?.kind === "settings" && <SettingsPanel close={close} t={t} settings={settings} onSaved={setSettings}
        language={language} theme={theme} sendMode={sendMode} setSendMode={changeSendMode}
        setLanguage={value => { setLanguage(value); remember(languageKey, value); }}
        setTheme={value => { setTheme(value); remember(themeKey, value); }} />}
      {removing && <Modal id="remove-project" title={t("移除项目？", "Remove project?")} size="sm" t={t} busy={deleteBusy}
        close={() => { if (!deleteBusy) setRemoving(undefined); }}>
        <div className="sk-dialog__body">
          <p>{removingCount === 0 ? t(`移除后，「${removing.project.name}」不再出现在列表里。这个项目里没有会话。`,
              `“${removing.project.name}” will no longer appear in the list. It holds no chats.`)
            : removingCount === 1 ? t(`移除后，「${removing.project.name}」不再出现在列表里，里面的 1 个会话改为无项目会话。`,
              `“${removing.project.name}” will no longer appear in the list. Its chat will become a chat without a project.`)
            : t(`移除后，「${removing.project.name}」不再出现在列表里，里面的 ${removingCount} 个会话改为无项目会话。`,
              `“${removing.project.name}” will no longer appear in the list. Its ${removingCount} chats will become chats without a project.`)}</p>
          <p className="sk-hint">{t("会话里的问答、结果和文件都保留。项目移除后不能恢复。",
            "Questions, answers, results and files in those chats are kept. A removed project cannot be restored.")}</p>
        </div>
        <div className="sk-dialog__foot">
          <button type="button" className="sk-btn sk-btn--ghost" data-autofocus disabled={deleteBusy}
            onClick={() => setRemoving(undefined)}>{t("取消", "Cancel")}</button>
          <button type="button" className="sk-btn sk-btn--danger" disabled={deleteBusy} onClick={() => void removeProject()}>
            {t("移除项目", "Remove project")}</button>
        </div>
      </Modal>}
      {naming && <RenameSessionDialog session={naming} t={t} close={() => setNaming(undefined)} onRenamed={title => {
        setSessions(rows => rows.map(row => row.session_id === naming.session_id ? { ...row, title } : row));
        setNaming(undefined);
      }} />}
      {deleting && <Modal id="delete-session" title={t("删除会话？", "Delete chat?")} size="sm" t={t} busy={deleteBusy}
        close={() => { if (!deleteBusy) setDeleting(undefined); }}>
        <div className="sk-dialog__body">
          <p>{t(`删除后，「${deleting.title || t("新会话", "New session")}」不再出现在列表里。`,
            `“${deleting.title || t("新会话", "New session")}” will no longer appear in the list.`)}</p>
          <p className="sk-hint">{t("从它分支出去的其他会话不受影响。会话里已存报告仍在个人数据区。",
            "Chats branched from it are not affected. Reports saved from it stay in your data.")}</p>
        </div>
        <div className="sk-dialog__foot">
          <button type="button" className="sk-btn sk-btn--ghost" data-autofocus disabled={deleteBusy}
            onClick={() => setDeleting(undefined)}>{t("取消", "Cancel")}</button>
          <button type="button" className="sk-btn sk-btn--danger" disabled={deleteBusy} onClick={() => void removeSession()}>
            {t("删除", "Delete")}</button>
        </div>
      </Modal>}
      {panel?.kind === "project" && <NewProjectDialog close={close} t={t}
        forSession={sessions.find(item => item.session_id === panel.for)} onCreated={projectCreated} />}
      {panel?.kind === "upload" && <UploadPanel close={close} t={t} session={panel.session} replace={panel.replace}
        databasesOnly={panel.database} saved={source => {
          if (panel.replace) {
            const last = conversation?.turns.filter(turn => turn.state !== "queued").at(-1);
            const swap = { session: panel.session, name: source.name, after: last?.request_id ?? "", previous: panel.replace, source };
            // Replacing the same file again with no round in between rewrites its note rather than stacking another.
            setSwaps(list => [...list.filter(item => !(item.session === swap.session && item.name === swap.name &&
              item.after === swap.after)), swap]);
          }
          refresh();
        setPanel(source.overview ? undefined : { kind: "sources", session: panel.session, ref: source.ref });
      }} />}
      {panel?.kind === "pick" && <PickPanel close={close} t={t} session={panel.session} introduce={introduceFile} upload={() => void addFile()} />}
      {panel?.kind === "sources" && <SourcesPanel close={close} t={t} session={panel.session} sources={sources} selected={panel.ref}
        changed={refresh} replace={source => setPanel({ kind: "upload", session: panel.session, replace: source })} />}
      {renaming && <RenameReportDialog report={renaming} t={t} close={() => setRenaming(undefined)}
        onRenamed={() => { setRenaming(undefined); refresh(); }} />}
      {removingReport && <DeleteReportDialog report={removingReport} t={t} close={() => setRemovingReport(undefined)}
        onDeleted={() => { setRemovingReport(undefined); setReportId(""); refresh(); }} />}
    </main>;
}
