import { useRef, useState, type FormEvent } from "react";
import { api, ApiError, errorText, type Project, type Session } from "./api";
import { Icon, IconButton, Modal, type Translate } from "./ui";

export function SessionList({ projects, sessions, current, select, create, unread, edit, remove, t }: {
  projects: Project[]; sessions: Session[]; current: string;
  create: (project: string) => void; unread: (session: Session) => boolean;
  select: (id: string) => void; edit: (session: Session) => void; remove: (session: Session) => void; t: Translate;
}) {
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const rows = (project: string | null) => sessions.filter(session => session.project_id === project).map(session => {
    const active = session.session_id === current;
    const name = session.title || t("新会话", "New session");
    return <div className={`sk-row sz-session-row${active ? " is-active" : ""}`} key={session.session_id}>
      <button type="button" className="sz-row-name" aria-current={active ? "page" : undefined} title={name}
        onClick={() => select(session.session_id)}>{session.parent_id && <Icon name="branch" />}
        <span className="sk-row__title">{name}</span>
      </button>
      {unread(session) && <span className="sz-unread" role="img" aria-label={t("有未读结果", "Unread result")} />}
      <IconButton className="sk-iconbtn sz-row-menu" label={t("移动会话", "Move session")} action={() => edit(session)} icon="folder-open" />
      <IconButton className="sk-iconbtn sz-row-menu" label={t("删除会话", "Delete session")} action={() => remove(session)} icon="trash" />
    </div>;
  });
  return <>
    {projects.map(project => {
      const id = project.project_id;
      const open = !collapsed[id];
      return <div key={id}>
        <button className="sk-row sk-row--project sz-project-row" type="button" aria-expanded={open}
          onClick={() => setCollapsed(state => ({ ...state, [id]: !state[id] }))}>
          <Icon name={open ? "folder-open" : "folder"} /><span className="sk-row__title">{project.name}</span>
        </button>
        {open && <div className="sz-project-sessions">
          <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => create(id)}
            aria-label={t(`在${project.name}新建会话`, `New session in ${project.name}`)}>
            <Icon name="plus" />{t("新会话", "New session")}
          </button>
          {rows(id)}
        </div>}
      </div>;
    })}
    <div className="sk-list__label">{t("无项目会话", "Sessions without a project")}</div>
    {rows(null)}
  </>;
}

export function ProjectPanel({ t, close, projects, session, saved, conflict }: {
  t: Translate; close: () => void; projects: Project[]; session?: Session; saved: () => void; conflict: () => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<{ command: string; input: string } | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const input = String(data.get(session ? "project" : "name"));
    const command = pending.current?.input === input ? pending.current.command : crypto.randomUUID();
    pending.current = { command, input };
    setBusy(true);
    setError("");
    try {
      if (session) await api.assignProject(session.session_id, command, input || null, session.project_id);
      else await api.createProject(command, input);
      saved();
    } catch (error) {
      setError(errorText(error, t));
      if (error instanceof ApiError && error.status === 409) conflict();
    } finally { setBusy(false); }
  }
  const title = session ? t("移动会话", "Move session") : t("新建项目", "New project");
  return <Modal title={title} id="project-dialog" close={close} t={t}>
    <form className="sz-fields" onSubmit={event => void submit(event)}>
      {session ? <>
        <p>{session.title || t("新会话", "New session")}</p>
        <label className="sz-field">{t("目标项目", "Destination project")}
          <select className="sk-input" name="project" aria-label={t("目标项目", "Destination project")} defaultValue={session.project_id || ""}>
            <option value="">{t("无项目会话", "No project")}</option>
            {projects.map(project => <option key={project.project_id} value={project.project_id}>{project.name}</option>)}
          </select>
        </label>
      </> : <label className="sz-field">{t("项目名称", "Project name")}
        <input className="sk-input" name="name" required /></label>}
      {error && <p role="alert">{error}</p>}
      <button className="sk-btn sk-btn--primary" disabled={busy}>{session ? t("移动", "Move") : t("创建项目", "Create project")}</button>
    </form>
  </Modal>;
}
