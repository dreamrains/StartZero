"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, enter, errorText, type PersonalFile, type Project, type Session, type Settings, type Source, type Turn } from "./api";
import { ConversationView, isRunning, stageLabel, useConversation } from "./conversation";
import { DataSpace, SettingsPanel, SourcesPanel, UploadPanel, type Language, type SendMode, type Theme } from "./panels";
import { ProjectPanel, SessionList } from "./projects";
import { Icon, IconButton, Modal, type Translate } from "./ui";

type Panel =
  | { kind: "settings" }
  | { kind: "project"; editing?: string }
  | { kind: "upload"; session: string; replace?: Source }
  | { kind: "sources"; session: string; ref: string };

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

export function Workspace() {
  const [page, setPage] = useState<"chat" | "data">("chat");
  const [sessions, setSessions] = useState<Session[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [session, setSession] = useState("");
  const [settings, setSettings] = useState<Settings>();
  const [files, setFiles] = useState<PersonalFile[]>();
  const [filesError, setFilesError] = useState<Error>();
  const [panel, setPanel] = useState<Panel>();
  const [connection, setConnection] = useState<"starting" | "connected" | "denied" | "offline">("starting");
  const [notice, setNotice] = useState<string | Error>("");
  const [readAnswers, setReadAnswers] = useState<Record<string, string>>({});
  const [version, setVersion] = useState(0);
  const [draft, setDraft] = useState("");
  const [deleting, setDeleting] = useState<Session>();
  const [deleteBusy, setDeleteBusy] = useState(false);
  const forkPending = useRef(false);
  const forkCommands = useRef(new Map<string, string>());
  const projectSessionCommands = useRef(new Map<string, string>());
  const [submitting, setSubmitting] = useState(false);
  const [search, setSearch] = useState(false);
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const [theme, setTheme] = useState<Theme>("system");
  const [language, setLanguage] = useState<Language>("system");
  const [sendMode, setSendMode] = useState<SendMode>("supplement");
  const [locale, setLocale] = useState("zh");
  const thread = useRef<HTMLDivElement>(null);
  const targetAnswer = useRef("");
  const initializedThread = useRef("");
  const opening = useRef<Promise<string> | null>(null);
  const introduction = useRef<{ command: string; session: string } | null>(null);
  const pendingInput = useRef<{ id: string; session: string; attempt: string; text: string } | null>(null);
  const t: Translate = (zh, en) => locale === "zh" ? zh : en;
  const failure = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.code === "access_denied") {
      setConnection("denied");
      setPanel(undefined);
      return;
    }
    if (error instanceof TypeError) { setConnection("offline"); return; }
    setNotice(error instanceof Error ? error : String(error));
  }, []);
  const { data: conversation, updateAnswer } = useConversation(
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
    api.personal().then(list => { if (active) setFiles(list); }).catch(error => {
      if (!active) return;
      setFilesError(error);
      if (error instanceof ApiError && error.code === "access_denied") failure(error);
    });
    return () => { active = false; };
  }, [page, connection, failure, version]);
  useEffect(() => {
    if (!session || !conversation || !thread.current || initializedThread.current === session) return;
    const wanted = targetAnswer.current;
    if (wanted) {
      const element = document.getElementById(wanted);
      if (element) element.scrollIntoView({ block: "start" });
      else setNotice(new ApiError(404, "answer_unavailable", "", ""));
      targetAnswer.current = "";
    } else thread.current.scrollTop = thread.current.scrollHeight;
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
      if (!event.key?.startsWith(readPrefix)) return;
      const identity = event.key.slice(readPrefix.length);
      setReadAnswers(values => ({ ...values, [identity]: event.newValue ?? "" }));
    }
    window.addEventListener("storage", readInAnotherWindow);
    return () => window.removeEventListener("storage", readInAnotherWindow);
  }, []);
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

  function select(id: string) {
    setSession(id);
    setPage("chat");
    setNotice("");
    initializedThread.current = "";
    remember(selectionKey, id);
    const url = new URL(location.href);
    url.searchParams.delete("answer_id");
    url.searchParams.delete("session_id");
    history.replaceState(null, "", url);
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
      await loadProjects();
    } catch (error) { failure(error); }
    finally { opening.current = null; }
  }

  async function branch(parent: string, turn: Turn, includeAnswer: boolean) {
    if (!turn.answer_id || forkPending.current) return;
    forkPending.current = true;
    const key = `${parent}/${turn.answer_id}/${includeAnswer}`;
    const command = forkCommands.current.get(key) || crypto.randomUUID();
    forkCommands.current.set(key, command);
    try {
      const result = await api.forkSession(parent, command, turn.answer_id, includeAnswer);
      forkCommands.current.delete(key);
      select(result.session_id);
      setDraft(includeAnswer ? "" : turn.question);
      await loadProjects();
      if (!includeAnswer) document.getElementById("question")?.focus();
    } catch (error) { failure(error); }
    finally { forkPending.current = false; }
  }

  async function removeSession() {
    if (!deleting || deleteBusy) return;
    setDeleteBusy(true);
    try {
      await api.deleteSession(deleting.session_id);
      if (session === deleting.session_id) { select(""); setDraft(""); }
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
        refresh();
      } catch (error) {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) pendingInput.current = null;
        failure(error);
      } finally { setSubmitting(false); }
      return;
    }
    const requestId = `req_${crypto.randomUUID()}`;
    performance.mark(`startzero:${requestId}:click`);
    try {
      const id = await ensureSession();
      const pending = sessionStorage.getItem(locator(id));
      if (pending) {
        try {
          await api.request(pending);
          sessionStorage.removeItem(locator(id));
          refresh();
          setNotice(t("上一条问题已找到，请检查后再发送。", "The preceding request was found. Check it before sending again."));
          return;
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 404) throw error;
        }
      }
      sessionStorage.setItem(locator(id), requestId);
      try {
        await api.ask(id, requestId, draft);
        performance.mark(`startzero:${requestId}:accepted`);
      } catch (error) {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          sessionStorage.removeItem(locator(id));
          throw error;
        }
        await api.request(requestId);
      }
      sessionStorage.removeItem(locator(id));
      setDraft("");
      initializedThread.current = "";
      refresh();
      setSessions(await api.sessions());
    } catch (error) { failure(error); }
    finally { setSubmitting(false); }
  }

  async function addFile() {
    if (connection !== "connected") return;
    try { setPanel({ kind: "upload", session: await ensureSession() }); }
    catch (error) { failure(error); }
  }

  const current = sessions.find(item => item.session_id === session);
  const currentProject = projects.find(project => project.project_id === current?.project_id);
  const title = current?.title || t("新会话", "New session");
  const sources = conversation?.sources || [];
  const noConnection = ["starting", "denied"].includes(connection);
  const disabled = connection !== "connected" || !settings?.configured || submitting || !draft.trim();
  const sessionRows = sessions.filter(item => (item.title || title).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  const close = () => setPanel(undefined);
  function changeSendMode(mode: SendMode) {
    setSendMode(mode);
    remember(sendModeKey, mode);
  }

  return <main className={`sk-app sk-scope${collapsed ? " is-collapsed" : ""}`}>
    <nav className="sk-rail" aria-label={t("主导航", "Main navigation")}>
      <div className="sk-logo" title="StartZero"><Icon name="logo" /></div>
      {collapsed && <IconButton icon="panel" label={t("展开列表", "Expand sidebar")} action={() => setCollapsed(false)} className="sk-rail__btn" />}
      <IconButton icon="home" label={t("会话", "Conversations")} action={() => setPage("chat")} className="sk-rail__btn" active={page === "chat"} />
      <IconButton icon="folder" label={t("数据空间", "Data space")} action={() => setPage("data")} className="sk-rail__btn" active={page === "data"} />
      <div className="sk-rail__spacer" />
      <IconButton icon="settings" label={t("设置", "Settings")} action={() => setPanel({ kind: "settings" })} className="sk-rail__btn" />
    </nav>
    <aside className="sk-list" aria-label={page === "chat" ? t("会话列表", "Conversations") : t("数据空间", "Data space")}>
      <div className="sk-list__head"><div className="sk-list__brand">StartZero</div>
        {page === "chat" && <IconButton icon="search" label={t("搜索会话", "Search sessions")} action={() => setSearch(!search)} />}
        <IconButton icon="panel" label={t("收起列表", "Collapse sidebar")} action={() => setCollapsed(true)} />
      </div>
      {page === "chat" ? <>
        <div className="sz-list-actions">
          <button className="sk-new" onClick={() => { setDraft(""); select(""); }}><Icon name="new" />{t("新会话", "New session")}</button>
          <IconButton icon="folder-open" label={t("新建项目", "New project")} action={() => setPanel({ kind: "project" })} />
        </div>
        {search && <div className="sk-search--side"><Icon name="search" /><input className="sk-input"
          aria-label={t("搜索会话", "Search sessions")} value={query} onChange={event => setQuery(event.target.value)} /></div>}
        <div className="sk-list__body">
          {!noConnection && <SessionList projects={projects} sessions={sessionRows} current={session} select={select}
            create={project => void newProjectSession(project)}
            unread={item => Boolean(item.latest_answer_id &&
              item.latest_answer_id !== (readAnswers[item.session_id] ?? remembered(readPrefix + item.session_id)))}
            edit={session => setPanel({ kind: "project", editing: session.session_id })} remove={setDeleting} t={t} />}
          {!noConnection && !sessionRows.length && <p className="sk-list__empty">{query ? t("没有匹配会话", "No matching sessions") :
            t("尚无会话", "No conversations yet")}</p>}
        </div>
      </> : <div className="sk-list__body"><div className="sk-list__label">{t("数据文件", "Data files")}</div></div>}
    </aside>
    <section className="sk-canvas">
      {noConnection ? <div className="sk-state" role="status">
        <span className="sk-state__icon"><Icon name={connection === "denied" ? "lock" : "loader"} /></span>
        <span className="sk-state__title">{connection === "denied" ? t("请从当前本机启动入口进入", "Open the current desktop entry") : t("正在连接本机应用", "Connecting to the local app")}</span>
        {connection === "denied" && <button className="sk-btn sk-btn--secondary" onClick={() => void connect()}>
          {t("重新连接", "Reconnect")}</button>}
      </div> : <>
        {connection === "offline" && <div className="sk-notice sk-notice--warn" role="status">{t("连接已断开，正在重连", "Disconnected. Reconnecting.")}</div>}
        {notice && <div className="sk-notice sk-notice--warn sk-notice--row" role="status"><Icon name="alert" />
          {typeof notice === "string" ? notice : errorText(notice, t)}
          <span className="sk-spacer" /><button className="sk-btn sk-btn--ghost" onClick={() => setNotice("")}>{t("关闭", "Dismiss")}</button>
        </div>}
        {page === "data" ? <DataSpace t={t} upload={() => void addFile()} files={files} loadError={filesError} sessions={sessions}
          projects={projects} current={session} changed={refresh} introduce={async selection => {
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
            setPanel({ kind: "sources", session: id, ref: result.ref });
            introduction.current = null;
          }} /> : <>
          <header className="sk-head">{currentProject && <><span>{currentProject.name}</span><span className="sk-sep">/</span></>}
            <span className="sk-head__title" title={title}>{title}</span><span className="sk-spacer" />
            <span className="sk-hint" id="model">{settings?.model}</span>
            {sources.length > 0 && <button className="sk-chip sk-chip--btn" onClick={() => setPanel({ kind: "sources", session, ref: "" })}>
              <Icon name="paperclip" />{t(`${sources.length} 个来源`, `${sources.length} sources`)}</button>}
          </header>
          <div className="sk-scroll" id="turns" ref={thread}><div className={`sk-col${conversation?.turns.length ? "" : " sk-empty"}`}>
            {conversation?.turns.length ? <ConversationView data={conversation} t={t} refresh={refresh} failure={failure} updateAnswer={updateAnswer}
              onBranch={(parent, turn, includeAnswer) => void branch(parent, turn, includeAnswer)}
              onRetrieve={text => setDraft(currentDraft => currentDraft ? `${currentDraft}\n${text}` : text)} /> :
              <><div className="sk-empty__mark"><Icon name="logo" /></div><h1 className="sk-empty__title">{t("今天想分析什么？", "What would you like to analyze?")}</h1>
                <div className="sk-suggest">
                  <button className="sk-suggest__btn" onClick={() => void addFile()}><Icon name="upload" />{t("上传文件", "Upload file")}</button>
                  <button className="sk-suggest__btn" onClick={() => setPage("data")}><Icon name="folder" />{t("查看数据空间", "View data space")}</button>
                </div></>}
          </div></div>
          <form className="sk-compose-wrap" onSubmit={event => void submit(event)}>
            <div className="sk-compose-inner">
              {!settings?.configured && <div className="sk-notice sk-notice--warn sk-notice--row">
                <Icon name="alert" />{t("尚未连接模型", "No model connected")}<span className="sk-spacer" />
                <button type="button" className="sk-link" onClick={() => setPanel({ kind: "settings" })}>{t("打开设置", "Open settings")}</button>
              </div>}
              <div className="sk-composer"><textarea id="question" className="sk-composer__text" rows={1}
                aria-label={t("输入问题", "Enter a question")} placeholder={t("描述你的分析需求…", "Describe what you want to analyze…")}
                value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={event => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }} />
                <div className="sk-composer__bar">
                  <IconButton icon="plus" label={t("上传文件", "Upload file")} action={() => void addFile()} />
                  {sources.slice(0, 4).map(source => <button type="button" className="sk-chip sk-chip--btn" key={source.ref}
                    onClick={() => setPanel({ kind: "sources", session, ref: source.ref })}>
                    <Icon name={source.readable ? "paperclip" : "lock"} />{source.name} v{source.version}</button>)}
                  {activeTurn && <>
                    <button type="button" className="sk-chip sk-chip--btn"
                      onClick={() => document.getElementById(activeTurn.attempt_id)?.scrollIntoView({ block: "nearest" })}>
                      <Icon name="activity" />{stageLabel(activeTurn.stage, t)}
                    </button>
                    <select className="sk-input" aria-label={t("发送方式", "Send mode")} value={sendMode}
                      onChange={event => changeSendMode(event.target.value as SendMode)}>
                      <option value="supplement">{t("补充当前分析", "Supplement current analysis")}</option>
                      <option value="queue">{t("排到下一轮", "Queue for next turn")}</option>
                    </select>
                  </>}
                  <span className="sk-spacer" /><button id="send" className={`sk-send${disabled ? " is-off" : ""}`}
                    disabled={disabled} aria-label={t("发送", "Send")}><Icon name="up" /></button>
                </div>
              </div>
            </div>
          </form>
        </>}
      </>}
    </section>
    {panel?.kind === "settings" && <SettingsPanel close={close} t={t} settings={settings} onSaved={setSettings}
      language={language} theme={theme}
      sendMode={sendMode} setSendMode={changeSendMode}
      setLanguage={value => { setLanguage(value); remember(languageKey, value); }}
      setTheme={value => { setTheme(value); remember(themeKey, value); }} />}
    {deleting && <Modal id="delete-session" title={t("删除会话", "Delete session")} t={t}
      close={() => { if (!deleteBusy) setDeleting(undefined); }}>
      <p>{t("确定删除这个会话？", "Delete this session?")}</p>
      <button type="button" className="sk-btn sk-btn--primary" disabled={deleteBusy} onClick={() => void removeSession()}>
        {t("删除", "Delete")}
      </button>
    </Modal>}
    {panel?.kind === "project" && <ProjectPanel close={close} t={t} projects={projects}
      session={sessions.find(item => item.session_id === panel.editing)} saved={() => { close(); void loadProjects(); }}
      conflict={() => void loadProjects()} />}
    {panel?.kind === "upload" && <UploadPanel close={close} t={t} session={panel.session} replace={panel.replace} saved={ref => {
      refresh();
      setPanel({ kind: "sources", session: panel.session, ref });
    }} />}
    {panel?.kind === "sources" && <SourcesPanel close={close} t={t} session={panel.session} sources={sources} selected={panel.ref}
      changed={refresh} replace={source => setPanel({ kind: "upload", session: panel.session, replace: source })} />}
  </main>;
}
