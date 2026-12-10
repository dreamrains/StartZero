import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, errorText, type DataLocation, type Description, type ImportTicket, type Page, type PersonalFile, type Project, type Session, type Settings, type Source, type SourceDetail } from "./api";
import { DataTable, Icon, Modal, scalar, type Translate } from "./ui";

export type Theme = "system" | "light" | "dark";
export type Language = "system" | "zh" | "en";
export type SendMode = "supplement" | "queue";
type PanelProps = { close: () => void; t: Translate };
const fileTypes = ".csv,.tsv,.txt,.xlsx,.xlsm,.json,.jsonl,.ndjson,.md,.sqlite,.sqlite3,.db";

export function SettingsPanel({ close, t, settings, onSaved, theme, setTheme, language, setLanguage,
  sendMode, setSendMode }: PanelProps & {
  settings?: Settings; onSaved: (settings: Settings) => void;
  theme: Theme; setTheme: (theme: Theme) => void;
  language: Language; setLanguage: (language: Language) => void;
  sendMode: SendMode; setSendMode: (mode: SendMode) => void;
}) {
  const [section, setSection] = useState("appearance");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const fields = [
    ["base_url", t("API 地址", "API base URL")], ["model", t("模型 ID", "Model ID")],
    ["api_key", t("访问密钥", "API key")], ["reasoning_effort", t("分析推理", "Analysis reasoning")],
    ["review_reasoning_effort", t("审核推理", "Review reasoning")], ["context_tokens", t("上下文窗口", "Context window")],
    ["max_input_tokens", t("输入上限", "Input limit")], ["max_output_tokens", t("输出上限", "Output limit")],
  ];
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    const draft = Object.fromEntries(Array.from(new FormData(event.currentTarget), ([key, value]) => [key, String(value)]));
    try {
      onSaved((await api.saveSettings(draft)).settings);
      setMessage(t("连接测试通过，已保存", "Connection verified and saved"));
    } catch (error) { setMessage(errorText(error, t)); }
    finally { setBusy(false); }
  }
  return <Modal title={t("设置", "Settings")} close={close} t={t} id="settings">
    <div className="sz-settings">
      <nav aria-label={t("设置分类", "Settings sections")}>
        {[["appearance", t("外观与语言", "Appearance and language")], ["model", t("模型连接", "Model connection")],
          ["location", t("数据位置", "Data location")],
          ["about", t("关于", "About")]].map(([id, label]) =>
          <button className={`sk-row ${section === id ? "is-active" : ""}`} aria-current={section === id ? "page" : undefined}
            key={id} onClick={() => setSection(id)}>{label}</button>)}
      </nav>
      <section>
        {section === "appearance" && <>
          <label className="sz-field">{t("外观", "Appearance")}
            <select className="sk-input" aria-label={t("外观", "Appearance")} value={theme} onChange={event => setTheme(event.target.value as Theme)}>
              <option value="system">{t("跟随系统", "System")}</option><option value="light">{t("浅色", "Light")}</option>
              <option value="dark">{t("深色", "Dark")}</option>
            </select>
          </label>
          <label className="sz-field">{t("界面语言", "Display language")}
            <select className="sk-input" aria-label={t("界面语言", "Display language")} value={language} onChange={event => setLanguage(event.target.value as Language)}>
              <option value="system">{t("跟随浏览器", "Browser preference")}</option>
              <option value="zh">简体中文</option><option value="en">English</option>
            </select>
          </label>
          <label className="sz-field">{t("运行中发送动作", "Send action during a run")}
            <select className="sk-input" value={sendMode} onChange={event => setSendMode(event.target.value as SendMode)}>
              <option value="supplement">{t("补充当前分析", "Supplement current analysis")}</option>
              <option value="queue">{t("排到下一轮", "Queue for next turn")}</option>
            </select>
          </label>
        </>}
        {section === "model" && <form className="sz-fields" onSubmit={event => void save(event)}>
          {fields.map(([key, label]) => <label className="sz-field" key={key}>
            {label}<input name={key} type={key === "api_key" ? "password" : "text"} className="sk-input"
              autoComplete="off" defaultValue={settings?.editable?.[key] ?? ""} />
          </label>)}
          {settings?.fields && <details>
            <summary>{t("生效配置", "Effective configuration")}</summary>
            <dl>{Object.entries(settings.fields).map(([key, field]) => <div key={key}>
              <dt>{fields.find(([id]) => id === key)?.[1] || key}</dt><dd>{scalar(field.value)} · {field.source}</dd>
            </div>)}</dl>
          </details>}
          <button className="sk-btn sk-btn--primary" disabled={busy}>{t("测试并保存", "Test and save")}</button>
          {message && <p role="status">{message}</p>}
        </form>}
        {section === "location" && <DataLocationPanel t={t} />}
        {section === "about" && <p>StartZero · V0.3</p>}
      </section>
    </div>
  </Modal>;
}

function DataLocationPanel({ t }: { t: Translate }) {
  const [value, setValue] = useState<DataLocation>();
  const [path, setPath] = useState("");
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmCleanup, setConfirmCleanup] = useState(false);
  const command = useRef<{ id: string; path: string } | null>(null);
  useEffect(() => {
    let live = true;
    api.dataLocation().then(result => { if (live) setValue(result); }).catch(error => { if (live) setError(errorText(error, t)); });
    return () => { live = false; };
  }, []);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!confirm) { setConfirm(true); return; }
    if (command.current?.path !== path) command.current = { path, id: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const result = await api.moveData(path, command.current.id);
      if (value) setValue({ ...value, can_move: false, ...result });
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  async function cleanup() {
    if (!value?.old_copy) return;
    if (!confirmCleanup) { setConfirmCleanup(true); return; }
    setBusy(true);
    setError("");
    try {
      await api.cleanupData(value.old_copy.path);
      setValue(await api.dataLocation());
      setConfirmCleanup(false);
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const label = value?.source === "saved" ? t("已选位置", "Saved location") :
    value?.source === "explicit" ? t("由启动参数指定", "Set by the launcher") :
    value?.source === "previous_install" ? t("上一版本数据位置", "Location from a previous installation") :
    t("默认位置", "Default location");
  return <div className="sz-fields">
    {value && <>
      <div><strong>{label}</strong><div className="sz-lines sk-mono">{value.path}</div></div>
      {value.bytes !== null && <p>{t("预计搬迁数据量", "Estimated data to move")} · {(value.bytes / (1024 * 1024)).toFixed(1)} MiB</p>}
      {value.restart_required && <p role="status">{t("搬迁完成，请重新启动以使用以下位置。", "Move complete. Restart to use this location.")}
        <br />{value.target}</p>}
      {value.old_copy && <div className="sz-fields">
        <strong>{t("旧数据副本", "Previous data copy")}</strong>
        <span className="sk-mono sz-lines">{value.old_copy.path}</span>
        <span>{t("可释放", "Reclaimable")} · {(value.old_copy.bytes / (1024 * 1024)).toFixed(1)} MiB</span>
        {confirmCleanup && <p role="status">{t("确认后将删除这个路径中的旧数据库和原件副本。", "Confirm to delete the previous database and original-file copies at this path.")}</p>}
        <button className="sk-btn sk-btn--secondary" disabled={busy} onClick={() => void cleanup()}>
          {confirmCleanup ? t("确认清理旧副本", "Confirm cleanup") : t("清理旧副本", "Clean up previous copy")}</button>
      </div>}
      {value.can_move && <form className="sz-fields" onSubmit={event => void submit(event)}>
        <label className="sz-field">{t("新位置的绝对路径", "Absolute path to new location")}
          <input className="sk-input" value={path} required onChange={event => { setPath(event.target.value); setConfirm(false); }} />
        </label>
        {value.path !== value.default && <button type="button" className="sk-link" onClick={() => {
          setPath(value.default); setConfirm(false);
        }}>{t("使用默认位置", "Use the default location")}</button>}
        {confirm && <p>{t("现有会话、答复和原件将复制到此目录。运行结束后可以重启使用新位置。", "Sessions, answers, and originals will be copied here. Restart after the move to use the new location.")}</p>}
        <button className="sk-btn sk-btn--primary" disabled={busy || !path.trim()}>
          {busy ? t("正在搬迁", "Moving data") : confirm ? t("确认搬迁", "Confirm move") : t("更改数据位置", "Change location")}
        </button>
      </form>}
    </>}
    {error && <p role="alert">{error}</p>}
  </div>;
}

export function UploadPanel({ close, t, session, saved, replace }: PanelProps & {
  session: string; saved: (ref: string) => void; replace?: Source;
}) {
  const [ticket, setTicket] = useState<Extract<ImportTicket, { status: "needs_sheet" }>>();
  const [fileName, setFileName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const delimited = /\.(csv|tsv|txt)$/i.test(fileName);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      if (ticket) {
        saved((await api.selectSheet(session, ticket.ticket_id, String(form.get("worksheet")))).ref);
      } else {
        const file = form.get("file");
        if (!(file instanceof File) || !file.name) return;
        const params = new URLSearchParams();
        if (delimited) params.set("encoding", String(form.get("encoding")));
        if (form.get("delimiter")) params.set("delimiter", String(form.get("delimiter")));
        const imported = await api.upload(session, file, params, replace);
        if ("ticket_id" in imported) setTicket(imported);
        else saved(imported.ref);
      }
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const title = ticket ? t("选择工作表", "Select worksheet") :
    replace ? t("上传新版本", "Upload new version") : t("上传文件", "Upload file");
  return <Modal title={title} id="upload-dialog" close={close} t={t}>
    <form className="sz-fields" onSubmit={event => void submit(event)}>
      {ticket ? <>
        <p>{ticket.filename}</p>
        <label className="sz-field">{t("工作表", "Worksheet")}
          <select className="sk-input" name="worksheet" aria-label={t("工作表", "Worksheet")} required defaultValue="">
            <option value="" disabled>{t("请选择", "Select")}</option>
            {ticket.worksheets.map(sheet => <option key={sheet}>{sheet}</option>)}
          </select>
        </label>
      </> : <>
        <label className="sz-field">{t("文件", "File")}<input id="upload" type="file" name="file" accept={fileTypes}
          required onChange={event => setFileName(event.currentTarget.files?.[0]?.name ?? "")} /></label>
        {delimited && <><label className="sz-field">{t("文本编码", "Text encoding")}
          <select className="sk-input" name="encoding"><option value="utf-8">UTF-8</option><option value="gb18030">GB18030</option></select>
        </label>
        <label className="sz-field">{t("分隔符", "Delimiter")}
          <select className="sk-input" name="delimiter">
            <option value="">{t("自动", "Auto")}</option><option value="comma">{t("逗号", "Comma")}</option>
            <option value="tab">{t("制表符", "Tab")}</option><option value="semicolon">{t("分号", "Semicolon")}</option>
            <option value="pipe">{t("竖线", "Pipe")}</option>
          </select>
        </label></>}
      </>}
      {error && <p role="alert">{error}</p>}
      <button className="sk-btn sk-btn--primary" disabled={busy}>{/\.(sqlite3?|db)$/i.test(fileName)
        ? t("导入并授权此会话查询", "Import and allow queries in this session") : t("导入", "Import")}</button>
    </form>
  </Modal>;
}

function DescriptionForm({ data, session, t, saved }: {
  data: SourceDetail; session: string; t: Translate; saved: () => void;
}) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [existing, setExisting] = useState(data.description);
  const [conflict, setConflict] = useState(false);
  const [draft, setDraft] = useState<Omit<Description, "revision">>(() => ({
    grain: existing?.grain ?? "", columns: existing?.columns ?? {},
  }));
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      await api.description(session, data.ref, { expected_revision: existing?.revision ?? 0, ...draft });
      setMessage(t("已保存说明", "Description saved"));
      saved();
    } catch (error) {
      setMessage(errorText(error, t));
      if (error instanceof ApiError && error.reason === "description_changed") {
        try {
          const latest = (await api.source(session, data.ref, 1)).description;
          setDraft(previous => ({
            grain: previous.grain === (existing?.grain ?? "") ? latest?.grain ?? "" : previous.grain,
            columns: Object.fromEntries(data.columns.map(column => [column, Object.fromEntries(
              (["meaning", "unit"] as const).map(field => {
                const value = previous.columns[column]?.[field] ?? "";
                return [field, value === (existing?.columns[column]?.[field] ?? "") ?
                  latest?.columns[column]?.[field] ?? "" : value];
              }),
            )])),
          }));
          setExisting(latest);
          setConflict(true);
        } catch (reloadError) { setMessage(errorText(reloadError, t)); }
      }
    }
    finally { setBusy(false); }
  }
  function change(column: string, field: "meaning" | "unit", value: string) {
    setDraft(current => ({ ...current, columns: { ...current.columns, [column]: { ...current.columns[column], [field]: value } } }));
  }
  return <details><summary>{t("编辑来源说明", "Edit source description")}</summary>
    <form className="sz-fields" onSubmit={event => void submit(event)}>
      {conflict && <div className="sk-notice" role="status">
        <p>{t(`当前保存版本 v${existing?.revision ?? 0}。已保留你的修改，请核对后保存。`,
          `Current saved revision v${existing?.revision ?? 0}. Your edits are kept. Check them before saving.`)}</p>
        {existing?.grain && <p>{existing.grain}</p>}
        {Object.entries(existing?.columns ?? {}).map(([column, fields]) => <p key={column}>
          {[column, fields.meaning, fields.unit].filter(Boolean).join(" · ")}</p>)}
      </div>}
      <label className="sz-field">{t("数据粒度", "Row grain")}
        <input className="sk-input" name="grain" disabled={busy} value={draft.grain}
          onChange={event => setDraft({ ...draft, grain: event.target.value })} /></label>
      {data.columns.map((column, index) => <fieldset key={index} className="sz-fields">
        <legend>{column}</legend>
        <label className="sz-field">{t("含义", "Meaning")}<input className="sk-input" name={`meaning-${index}`} disabled={busy}
          value={draft.columns[column]?.meaning ?? ""} onChange={event => change(column, "meaning", event.target.value)} /></label>
        <label className="sz-field">{t("单位", "Unit")}<input className="sk-input" name={`unit-${index}`} disabled={busy}
          value={draft.columns[column]?.unit ?? ""} onChange={event => change(column, "unit", event.target.value)} /></label>
      </fieldset>)}
      <button className="sk-btn sk-btn--secondary" disabled={busy}>{t("保存说明", "Save description")}</button>
      {message && <p role="status">{message}</p>}
    </form>
  </details>;
}

function SQLiteQueryForm({ session, database, sources, t, saved }: {
  session: string; database: string; sources: Source[]; t: Translate; saved: (ref: string) => void;
}) {
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<{ key: string; command: string } | null>(null);
  const prior = sources.find(source => source.ref === target);
  async function query(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const query = { name: prior?.name ?? String(form.get("name")),
        sql: String(form.get("sql")), parameters: String(form.get("parameters")) || "[]", expected_version: prior?.version,
      };
      const key = JSON.stringify([database, query]);
      if (pending.current?.key !== key) pending.current = { key, command: crypto.randomUUID() };
      const snapshot = await api.querySQLite(session, database, { command_id: pending.current.command, ...query });
      pending.current = null;
      saved(snapshot.ref);
    } catch (error) {
      setError(error instanceof SyntaxError ? t("绑定参数须为合法 JSON", "Enter valid JSON for the bound parameters") :
        errorText(error, t));
    }
    finally { setBusy(false); }
  }
  return <form className="sz-fields" onSubmit={query} onChange={() => { if (!busy) pending.current = null; }}>
    <label className="sz-field">{t("保存查询快照", "Save query snapshot")}
      <select className="sk-input" value={target} onChange={event => setTarget(event.target.value)}>
        <option value="">{t("新建快照", "New snapshot")}</option>
        {sources.filter(source => source.format === "sqlite-snapshot").map(source => <option value={source.ref} key={source.ref}>
          {t("刷新", "Refresh")} {source.name} v{source.version}</option>)}
      </select>
    </label>
    {!prior && <label className="sz-field">{t("快照名称", "Snapshot name")}
      <input className="sk-input" name="name" required maxLength={128} />
    </label>}
    <label className="sz-field">{t("只读 SQL", "Read-only SQL")}
      <textarea className="sk-input" name="sql" required rows={4} />
    </label>
    <label className="sz-field">{t("绑定参数（JSON 数组或对象）", "Bound parameters (JSON array or object)")}
      <input className="sk-input" name="parameters" placeholder="[]" />
    </label>
    {error && <p role="alert">{error}</p>}
    <div className="sz-actions"><button className="sk-btn sk-btn--primary" disabled={busy}>
      {busy ? t("查询中", "Querying") : t("执行并保存", "Run and save")}</button></div>
  </form>;
}

export function SourcesPanel({ close, t, sources, selected, session, changed, replace }: PanelProps & {
  sources: Source[]; selected: string; session: string; changed: () => void; replace: (source: Source) => void;
}) {
  const [ref, select] = useState(selected);
  const [limit, setLimit] = useState(10);
  const [revision, reload] = useState(0);
  const [detail, setDetail] = useState<SourceDetail>();
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [removed, setRemoved] = useState("");
  const target = sources.find(source => source.ref === ref);
  const readable = target?.readable && removed !== ref;
  const command = useRef<{ id: string; source: string } | null>(null);
  useEffect(() => {
    setDetail(undefined);
    setError("");
    setConfirm(false);
    if (!ref) return;
    let current = true;
    api.source(session, ref, limit).then(value => { if (current) setDetail(value); }).catch(error => {
      if (current) setError(errorText(error, t));
    });
    return () => { current = false; };
  }, [ref, session, limit, revision, readable]);
  async function revoke() {
    if (!confirm) return setConfirm(true);
    if (!target?.source_id) return;
    if (command.current?.source !== target.source_id) command.current = { id: crypto.randomUUID(), source: target.source_id };
    setBusy(true);
    try {
      await api.removeBinding(session, target.source_id, command.current.id);
      setRemoved(ref);
      setDetail(undefined);
      reload(value => value + 1);
      changed();
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  return <Modal title={t("会话来源", "Session sources")} close={close} t={t} id="source-details">
    {!sources.length && <p>{t("尚无数据来源", "No sources yet")}</p>}
    {sources.length > 0 && <label className="sz-field">{t("来源版本", "Source version")}
      <select className="sk-input" aria-label={t("来源版本", "Source version")} value={ref} onChange={event => select(event.target.value)}>
        <option value="">{t("请选择", "Select")}</option>
        {sources.map(source => <option value={source.ref} key={source.ref}>
          {source.name} v{source.version}{source.worksheet && ` · ${source.worksheet}`}
          {!source.readable && t(" · 已撤销读取", " · Revoked")}
        </option>)}
      </select></label>}
    {detail && detail.ref === ref && readable && <div className="sz-fields">
      {detail.format === "sqlite" ? <>
        <p>{detail.filename}</p>
        <SQLiteQueryForm key={ref} session={session} database={ref} sources={sources} t={t}
          saved={snapshot => { select(snapshot); changed(); }} />
      </> : <>
      <p>{detail.filename}{detail.worksheet && ` · ${detail.worksheet}`} · {t(`${detail.row_count} 行`, `${detail.row_count} rows`)}</p>
      <label className="sz-field">{t("预览行数", "Preview rows")}
        <select className="sk-input" value={limit} onChange={event => setLimit(Number(event.target.value))}>
          {Array.from({ length: 50 }, (_, i) => <option key={i}>{i + 1}</option>)}
        </select>
      </label>
      {detail.note && <p>{detail.note}</p>}
      {Boolean(detail.table_info?.missing_formula_caches) && <p>
        {t("未缓存的公式值在预览中显示为空。", "Formulas with no cached value appear blank in the preview.")}</p>}
      <DataTable columns={detail.columns} rows={detail.rows} />
      <DescriptionForm data={detail} session={session} t={t} saved={() => reload(value => value + 1)} />
      </>}
      {confirm && <p role="status">{t("移除后，当前会话中依赖此绑定的内容会收窄。", "Content in this session that depends on this binding will be restricted.")}</p>}
      <div className="sz-actions">
        {detail.format !== "sqlite-snapshot" && <button className="sk-btn sk-btn--secondary" onClick={() => replace(detail)}>
          {t("上传新版本", "Upload new version")}</button>}
        <button className="sk-btn sk-btn--secondary" disabled={busy || !target?.source_id} onClick={() => void revoke()}>
          {confirm ? t("确认移除", "Confirm removal") : t("从此会话移除", "Remove from this session")}</button>
      </div>
    </div>}
    {error && <p role="alert">{error}</p>}
  </Modal>;
}

type Introduction = {
  command: string; file: string; version: string; worksheet: string | null; target: string;
};
type FileActions = {
  sessions: Session[]; projects: Project[]; current: string; introduce: (selection: Introduction) => Promise<void>; changed: () => void;
};

export function DataSpace({ t, upload, files, loadError, ...actions }: FileActions & {
  t: Translate; upload: () => void; files?: PersonalFile[]; loadError?: Error;
}) {
  const [fileId, select] = useState("");
  const file = files?.find(file => file.file_id === fileId);
  return <>
    <header className="sk-head"><span className="sk-head__title">{t("数据空间", "Data space")}</span><span className="sk-spacer" />
      <button className="sk-btn sk-btn--primary" onClick={upload}><Icon name="upload" />{t("上传文件", "Upload file")}</button>
    </header>
    <div className="sk-scroll"><div className="sk-col sz-asset-list">
      {loadError ? <div><p role="alert">{t("文件列表加载失败", "Could not load files")} · {errorText(loadError, t)}</p>
        <button className="sk-btn sk-btn--secondary" onClick={actions.changed}>{t("重试", "Retry")}</button></div> :
        file ? <PersonalPreview key={file.file_id} file={file} close={() => select("")} t={t} {...actions} /> :
        !files ? <p role="status">{t("正在加载文件", "Loading files")}</p> :
        !files.length ? <p>{t("尚无文件", "No files yet")}</p> :
          <table className="sk-table">
            <thead><tr><th>{t("文件", "File")}</th><th>{t("版本", "Version")}</th><th>{t("状态", "Status")}</th></tr></thead>
            <tbody>{files.map(file => {
              const latest = file.versions[0];
              return <tr key={file.file_id}><td><button className="sk-link" onClick={() => select(file.file_id)}>
                {latest.filename}</button></td><td>v{latest.version}</td><td>{fileStatus(latest.status, t)}</td></tr>;
            })}</tbody>
          </table>}
    </div></div>
  </>;
}

function fileStatus(status: string, t: Translate) {
  const labels: Record<string, string> = { available: t("可读", "Available"), revoked: t("已撤销读取", "Revoked"),
    missing: t("原文件缺失", "Original file missing"), corrupt: t("原文件损坏", "Original file damaged") };
  return labels[status] || status;
}

function PersonalPreview({ file, close, t, sessions, projects, current, introduce, changed }: PanelProps & FileActions & { file: PersonalFile }) {
  const [id, setId] = useState(file.versions[0].file_version_id);
  const [worksheet, setWorksheet] = useState("");
  const [limit, setLimit] = useState(10);
  const [page, setPage] = useState<Page>();
  const [error, setError] = useState("");
  const [target, setTarget] = useState(current);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [revoked, setRevoked] = useState("");
  const pending = useRef<{ key: string; command: string } | null>(null);
  const version = file.versions.find(version => version.file_version_id === id);
  const sheet = worksheet || version?.worksheets[0] || "";
  const status = revoked === id ? "revoked" : version?.status;
  useEffect(() => {
    setPage(undefined);
    setError("");
    if (status !== "available") return;
    let current = true;
    api.personalPreview(file.file_id, id, sheet, limit).then(value => { if (current) setPage(value); }).catch(error => {
      if (current) setError(errorText(error, t));
    });
    return () => { current = false; };
  }, [file.file_id, id, sheet, limit, status]);

  async function update(kind: "bind" | "revoke") {
    if (kind === "revoke" && !confirm) { setConfirm(true); return; }
    const key = JSON.stringify([kind, id, sheet, target]);
    if (pending.current?.key !== key) pending.current = { key, command: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      if (kind === "revoke") {
        await api.revokeVersion(file.file_id, id, pending.current.command);
        setRevoked(id);
        setConfirm(false);
        changed();
      } else {
        await introduce({ command: pending.current.command, file: file.file_id, version: id, worksheet: sheet || null, target });
      }
      pending.current = null;
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  return <div className="sz-fields">
    <button className="sk-link" onClick={close}>{t("返回文件列表", "Back to files")}</button>
    <h2>{version?.filename}</h2>
    <label className="sz-field">{t("版本", "Version")}
      <select className="sk-input" value={id} onChange={event => { setId(event.target.value); setWorksheet(""); setConfirm(false); }}>
        {file.versions.map(v => <option value={v.file_version_id} key={v.file_version_id}>v{v.version} · {fileStatus(v.status, t)}</option>)}
      </select>
    </label>
    {Boolean(version?.worksheets.length) && <label className="sz-field">{t("工作表", "Worksheet")}
      <select className="sk-input" value={sheet} onChange={event => setWorksheet(event.target.value)}>
        {version?.worksheets.map(name => <option key={name}>{name}</option>)}
      </select>
    </label>}
    <label className="sz-field">{t("预览行数", "Preview rows")}
      <select className="sk-input" value={limit} onChange={event => setLimit(Number(event.target.value))}>
        {Array.from({ length: 50 }, (_, i) => <option key={i}>{i + 1}</option>)}
      </select>
    </label>
    {status && status !== "available" && <p role="status">{fileStatus(status, t)}</p>}
    {page && status === "available" && <>
      <p role="status">{t(`显示 ${page.rows.length} 行，共 ${page.row_count} 行`,
        `Showing ${page.rows.length} of ${page.row_count} rows`)}</p>
      <DataTable columns={page.columns} rows={page.rows} />{page.note && <p>{page.note}</p>}</>}
    {status === "available" && <>
      <label className="sz-field">{t("目标会话", "Target session")}
        <select className="sk-input" aria-label={t("目标会话", "Target session")} value={target} onChange={event => setTarget(event.target.value)}>
          <option value="">{t("新会话", "New session")}</option>
          {sessions.map(session => {
            const project = projects.find(project => project.project_id === session.project_id);
            return <option key={session.session_id} value={session.session_id}>
              {project ? `${project.name} / ` : ""}{session.title || session.session_id}
            </option>;
          })}
        </select>
      </label>
      {confirm && <p role="status">{t("撤销后，所有会话均不能读取该原件版本。", "All sessions will lose access to this file version.")}</p>}
      <div className="sz-actions">
        <button className="sk-btn sk-btn--primary" disabled={busy} onClick={() => void update("bind")}>{t("加入会话", "Add to session")}</button>
        <button className="sk-btn sk-btn--secondary" disabled={busy} onClick={() => void update("revoke")}>
          {confirm ? t("确认撤销版本读取", "Confirm version revocation") : t("撤销此版本的读取权限", "Revoke this file version")}</button>
      </div>
    </>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
