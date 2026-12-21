import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, errorText, type Project, type Session } from "./api";
import { Field, Icon, IconButton, Modal, type Translate } from "./kit";
import { useDragSort } from "./sort";

// Which groups of the chat list are folded. Kept in local storage, so the list is as it was left after a reload.
const foldedKey = "kratos.list-folded";
const projectKey = (project: Project) => `project:${project.project_id}`;
function readFolded(): Record<string, boolean> {
  try {
    const value = JSON.parse(localStorage.getItem(foldedKey) || "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch { return {}; }
}
// The order the user dragged the projects into. It belongs to this browser, like the folds: nothing but this list
// reads it, so it is not kept in the store.
export const projectOrderKey = "kratos.project-order";
export function readProjectOrder(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(projectOrderKey) || "[]");
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
  } catch { return []; }
}
/** Projects in the arranged order. The arrangement does not know a project that is new, or was created in another
 *  window: those follow in the order they were created. */
export function orderedProjects(projects: Project[], order: string[]) {
  const rank = new Map(order.map((id, index) => [id, index]));
  return projects.slice().sort((a, b) => (rank.get(a.project_id) ?? order.length) - (rank.get(b.project_id) ?? order.length));
}

export function SessionList({ projects, order, arrange, sessions, current, select, create, newChat, newProject, unread, menu,
  projectMenu, searching, t }: {
  projects: Project[]; order: string[]; arrange: (order: string[]) => void; sessions: Session[]; current: string;
  create: (project: string) => void; newChat: () => void; newProject: () => void;
  unread: (session: Session) => boolean; select: (id: string) => void; searching: boolean;
  menu: (session: Session, anchor: HTMLElement) => void;
  projectMenu: (project: Project, anchor: HTMLElement) => void; t: Translate;
}) {
  const [folded, setFolded] = useState<Record<string, boolean>>(readFolded);
  const setFold = (keys: string[], value: boolean) => setFolded(state =>
    keys.some(key => state[key] !== value) ? { ...state, ...Object.fromEntries(keys.map(key => [key, value])) } : state);
  useEffect(() => {
    try { localStorage.setItem(foldedKey, JSON.stringify(folded)); }
    catch {
      // Without storage the folds last for this page.
    }
  }, [folded]);
  // A chat that is opened is shown in the list: the groups it sits in unfold. They can be folded again afterwards.
  const activeProject = current ? sessions.find(session => session.session_id === current)?.project_id : undefined;
  const activeGroups = activeProject ? ["projects", `project:${activeProject}`] : activeProject === null ? ["loose"] : [];
  useEffect(() => { setFold(activeGroups, false); }, [current, activeProject]);
  // A project that has just been created is shown as well.
  const known = useRef(projects.map(project => project.project_id));
  const added = projects.some(project => !known.current.includes(project.project_id));
  useEffect(() => {
    known.current = projects.map(project => project.project_id);
    if (added) setFold(["projects"], false);
  }, [projects]);
  const nameOf = (session: Session) => session.title || t("新会话", "New session");
  const pathOf = (session: Session) => {
    const project = projects.find(item => item.project_id === session.project_id);
    return `${project ? project.name : t("无项目会话", "No project")} / ${nameOf(session)}`;
  };
  // The list has two columns, the icon slot and the title. A project row shows its folder in the slot and a chat row
  // shows a branch mark or nothing, so every chat title lines up with the project names.
  const rows = (project: string | null) => sessions.filter(session => session.project_id === project).map(session => {
    const active = session.session_id === current;
    return <div className={`sk-row sz-session-row${project ? " sk-row--child" : ""}${active ? " is-active" : ""}`}
      key={session.session_id}>
      <button type="button" className="sk-row__btn" data-tip={pathOf(session)} aria-current={active ? "page" : undefined}
        onClick={() => select(session.session_id)}>
        <span className="sk-row__icon">{session.parent_id && <Icon name="branch" className="ic-14 sk-row__fork" />}</span>
        <span className="sk-row__title">{nameOf(session)}</span>
      </button>
      {/* The slot holds one mark: a round waiting for the user or one that failed, else an unread answer. */}
      {session.attention_state === "awaiting_confirmation" || session.attention_state === "failed" ?
        <span className="sk-row__status" role="img" data-attention={session.attention_state}
          aria-label={session.attention_state === "failed" ? t("上一轮分析失败", "Last round failed") : t("等待你确认", "Waiting for you")}
          data-tip={session.attention_state === "failed" ? t("上一轮分析失败", "Last round failed") : t("等待你确认", "Waiting for you")}>
          <Icon name={session.attention_state === "failed" ? "alert" : "clock"} className="ic-14" /></span> :
        unread(session) && <span className="sk-row__status" role="img" aria-label={t("有未读结果", "Unread result")}>
          <i className="sk-dot" /></span>}
      <IconButton small className="sk-iconbtn sk-row__more" icon="more" label={t("更多", "More")}
        action={button => menu(session, button)} />
    </div>;
  });
  // A search lists only what matches and ignores folding. Otherwise both group headings stay, whatever they hold:
  // they are also where a project and a chat outside projects are started from.
  const listed = orderedProjects(projects, order);
  const sortable = !searching && listed.length > 1;
  // A project is dragged into another order by its grip; the new order is handed over when it is dropped.
  const body = useRef<HTMLDivElement>(null);
  const sort = useDragSort(body, (id, to) => {
    const ids = listed.map(project => project.project_id);
    ids.splice(ids.indexOf(id), 1);
    ids.splice(to, 0, id);
    arrange(ids);
  });
  const shown = listed.filter(project => !searching || sessions.some(session => session.project_id === project.project_id));
  const loose = sessions.filter(session => !session.project_id);
  const projectsOpen = searching || !folded.projects;
  const looseOpen = searching || !folded.loose;
  const projectOpen = (project: Project) => searching || !folded[projectKey(project)];
  // The heading of a group: clicking the title folds the whole group. The arrow sits right after the title and the
  // "+" at the end of the row; both appear on hover or focus, and the arrow stays while the group is folded.
  // A group with nothing in it has no arrow.
  const heading = (key: string, title: string, open: boolean, content: boolean, actions: ReactNode) =>
    <div className="sk-row sk-row--group">
      {content ? <button type="button" className="sk-row__btn" aria-expanded={open} onClick={() => setFold([key], open)}>
        <span className="sk-row__title">{title}</span>
        <span className="sk-row__chev sk-row__more" aria-hidden="true"><Icon name={open ? "chev-d" : "chev-r"} className="ic-14" /></span>
      </button> : <div className="sk-row__btn sz-group__idle"><span className="sk-row__title">{title}</span></div>}
      {actions}
    </div>;
  const drag = sort.active;
  return <>
    <div className={`sk-list__body${drag ? " is-sorting" : ""}`} ref={body}>
      {(shown.length > 0 || !searching) && heading("projects", t("项目", "Projects"), projectsOpen, shown.length > 0,
        <IconButton small className="sk-iconbtn sk-row__more" icon="plus" label={t("新建项目", "New project")} action={newProject} />)}
      {projectsOpen && shown.map(project => {
        // Clicking a project row folds or unfolds it; the folder icon shows which.
        const open = projectOpen(project);
        return <div className={`sk-project${drag?.id === project.project_id ? " is-dragging" : ""}`} data-block={project.project_id}
          key={project.project_id}>
          <div className="sk-row sk-row--project">
            {sortable && <button type="button" className="sk-grip" data-tip={t("拖动调整顺序", "Drag to reorder")}
              aria-label={t(`调整「${project.name}」的顺序`, `Reorder “${project.name}”`)}
              {...sort.grip(project.project_id, () => setFold([projectKey(project)], open))}>
              <Icon name="grip" className="ic-14" /></button>}
            <button type="button" className="sk-row__btn" aria-expanded={open} onClick={() => setFold([projectKey(project)], open)}>
              <Icon name={open ? "folder-open" : "folder"} className="sk-row__folder" />
              <span className="sk-row__title">{project.name}</span>
            </button>
            <IconButton small className="sk-iconbtn sk-row__more" icon="plus" tip={t("在此项目中新建会话", "New chat in this project")}
              label={t(`在${project.name}新建会话`, `New session in ${project.name}`)} action={() => create(project.project_id)} />
            <IconButton small className="sk-iconbtn sk-row__more" icon="more" label={t("更多", "More")}
              action={button => projectMenu(project, button)} />
          </div>
          {open && <div className="sk-project__sessions sz-project-sessions">{rows(project.project_id)}</div>}
        </div>;
      })}
      {(loose.length > 0 || !searching) && heading("loose", t("无项目会话", "No project"), looseOpen, loose.length > 0,
        <IconButton small className="sk-iconbtn sk-row__more" icon="plus"
          label={t("新建无项目会话", "New chat without a project")} action={newChat} />)}
      {looseOpen && rows(null)}
      {!sessions.length && <div className="sk-list__empty">{searching ? t("没有匹配的会话", "No matching chats") : <>
        {t("还没有会话", "No chats yet")}<br />{t("新建一个会话开始分析，项目可以稍后再建，会话随时能移入或移出。",
          "Start a chat to begin analyzing. Projects can come later, and chats can be moved any time.")}</>}</div>}
    </div>
    {/* Where the dragged project stands, for screen readers */}
    <span className="sk-sr" role="status" aria-live="polite">{drag
      ? t(`第 ${drag.to + 1} 位，共 ${listed.length} 位`, `Position ${drag.to + 1} of ${listed.length}`) : ""}</span>
  </>;
}

export function NewProjectDialog({ close, t, forSession, onCreated }: {
  close: () => void; t: Translate; forSession?: Session;
  onCreated: (project: Project, session: Session | undefined) => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // The same command is reused after a failure, so a retry never creates the project twice.
  const command = useRef<string | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    command.current ||= crypto.randomUUID();
    setBusy(true);
    setError("");
    try {
      const project = await api.createProject(command.current, name.trim());
      await onCreated(project, forSession);
      close();
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  return <Modal id="project-dialog" title={t("新建项目", "New project")} size="sm" t={t} busy={busy}
    close={() => { if (!busy) close(); }}>
    <form className="sz-dialog-form" onSubmit={event => void submit(event)}>
      <div className="sk-dialog__body">
        <Field label={t("名称", "Name")}>
          <input className="sk-input" aria-label={t("名称", "Name")} value={name} maxLength={80} data-autofocus
            onChange={event => setName(event.target.value)} />
        </Field>
        <p className="sk-hint" style={{ marginTop: 10 }}>{t("只需填名称，不选择文件夹。「新会话」创建的会话不归属任何项目。",
          "A name is all it takes; there is no folder to pick. Chats started from “New chat” belong to no project.")}</p>
        {error && <p role="alert" className="sk-field__err" style={{ marginTop: 10 }}>{error}</p>}
      </div>
      <div className="sk-dialog__foot">
        <button type="button" className="sk-btn sk-btn--ghost" disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
        <button type="submit" className="sk-btn sk-btn--primary" disabled={busy || !name.trim()}>{t("创建", "Create")}</button>
      </div>
    </form>
  </Modal>;
}

export function RenameSessionDialog({ session, t, close, onRenamed }: {
  session: Session; t: Translate; close: () => void; onRenamed: (title: string) => void;
}) {
  const [name, setName] = useState(session.title ?? "");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try { onRenamed((await api.renameSession(session.session_id, name)).title); }
    catch (error) { setError(errorText(error, t)); setBusy(false); }
  }
  return <Modal id="rename-session" title={t("重命名", "Rename")} size="sm" t={t} busy={busy}
    close={() => { if (!busy) close(); }}>
    <form className="sz-dialog-form" onSubmit={submit}>
      <div className="sk-dialog__body">
        <Field label={t("名称", "Name")}>
          <input className="sk-input" aria-label={t("名称", "Name")} value={name} autoComplete="off" data-autofocus
            disabled={busy} onFocus={event => event.target.select()} onChange={event => setName(event.target.value)} />
        </Field>
        {error && <p role="alert" className="sk-field__err">{error}</p>}
      </div>
      <div className="sk-dialog__foot">
        <button type="button" className="sk-btn sk-btn--ghost" disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
        <button type="submit" className="sk-btn sk-btn--primary" disabled={busy || !name.trim()}>{t("保存", "Save")}</button>
      </div>
    </form>
  </Modal>;
}
