"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, errorText, type DataLocation, type Description, type ImportTicket, type Page, type PersonalFile,
  type Project, type Session, type Settings, type Source, type SourceDetail } from "./api";
import { typeLabel } from "./profile";
import { Disclosure, Field, Icon, IconButton, Modal, Select, type Translate } from "./kit";
import { DataTable, scalar } from "./ui";

export type Theme = "system" | "light" | "dark";
export type Language = "system" | "zh" | "en";
export type SendMode = "supplement" | "queue";
type PanelProps = { close: () => void; t: Translate };
const fileTypes = ".csv,.tsv,.txt,.xlsx,.json,.jsonl,.sqlite,.sqlite3,.db";

/* ---------- settings ---------- */

function Appearance({ t, theme, setTheme, language, setLanguage }: {
  t: Translate; theme: Theme; setTheme: (theme: Theme) => void; language: Language; setLanguage: (language: Language) => void;
}) {
  const themes: [Theme, string, string][] = [["light", "", t("浅色", "Light")], ["dark", "sk-mini--dark", t("深色", "Dark")],
    ["system", "sk-mini--auto", t("跟随系统", "System")]];
  const languageLabel = t("界面语言", "Display language");
  return <>
    <h3>{t("外观与语言", "Appearance & language")}</h3>
    <p className="sk-settings__desc">{t("只改变界面呈现。切换时保留当前输入、待答卡和阅读位置。",
      "Changes presentation only. Your draft, pending cards and reading position are kept.")}</p>
    <div className="sk-form">
      <Field label={t("外观", "Appearance")}>
        <div className="sk-theme-pick" role="radiogroup" aria-label={t("外观", "Appearance")}>
          {themes.map(([value, preview, name]) => <label key={value} className={`sk-theme-opt${theme === value ? " is-checked" : ""}`}>
            <input className="sk-opt__in" type="radio" name="set-theme" value={value} checked={theme === value}
              onChange={() => setTheme(value)} />
            <span className={`sk-mini ${preview}`} aria-hidden="true" /><span className="sk-theme-opt__name">{name}</span>
          </label>)}
        </div>
      </Field>
      <Field label={languageLabel} hint={t("手动选择优先，其次跟随浏览器，都没有时回退英文。切换不改写已保存的答复与文件。",
        "Your choice wins, then the browser setting, falling back to English. Switching never rewrites saved answers or files.")}>
        <Select label={languageLabel} value={language} onChange={value => setLanguage(value as Language)} options={[
          { value: "system", label: t("跟随浏览器", "Browser preference") }, { value: "zh", label: "简体中文" },
          { value: "en", label: "English" }]} />
      </Field>
    </div>
  </>;
}

function Run({ t, sendMode, setSendMode, settings, onSaved }: {
  t: Translate; sendMode: SendMode; setSendMode: (mode: SendMode) => void;
  settings?: Settings; onSaved: (settings: Settings) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  async function setPython(enabled: boolean) {
    setSaving(true);
    setError("");
    try { onSaved(await api.setPythonEnabled(enabled)); }
    catch (error) { setError(errorText(error, t)); }
    finally { setSaving(false); }
  }
  const choice = (value: SendMode, name: string, description: string) => <label className="sk-choice">
    <input className="sk-opt__in" type="radio" name="set-send" value={value} checked={sendMode === value}
      onChange={() => setSendMode(value)} /><span className="sk-radio" aria-hidden="true" />
    <span className="sk-choice__body"><span className="sk-choice__name">{name}</span>
      <span className="sk-choice__desc">{description}</span></span>
  </label>;
  return <>
    <h3>{t("运行与发送", "Run & send")}</h3>
    <p className="sk-settings__desc">{t("决定分析进行时，发送键把新消息放在哪里。", "Decides where the send button puts a new message while an analysis is running.")}</p>
    <div className="sk-form"><div className="sk-field"><label>{t("运行中发送时", "When sending during a run")}</label>
      {choice("supplement", t("补充当前分析", "Add to current analysis"),
        t("在已发出的工具完成后、下一次分析前生效", "Applies after running tools finish, before the next analysis pass"))}
      {choice("queue", t("排到下一轮", "Queue for next round"),
        t("作为独立请求，等当前分析结束后再发", "Sent as its own request after the current analysis ends"))}
      <div className="sk-hint">{t("输入区旁的方式菜单与这里同步。", "The menu next to the composer stays in sync with this.")}</div>
    </div><div className="sk-field"><label>{t("执行权限", "Execution")}</label>
      {/* The switch is on when free Python is off: what it names is what the user turns on. */}
      <label className="sk-switchrow">
        <span className="sk-switchrow__body">
          <span className="sk-switchrow__name">{t("禁用自由 Python", "Disable free Python")}</span>
          <span className="sk-switchrow__desc">{t("开启后，新的分析不再运行自由写出的 Python 代码，只使用已登记的分析方法。" +
            "开启前已发出的请求，会在进程启动前按这项设置复核。",
            "When on, new analyses no longer run freely written Python code and use registered methods only. " +
            "Requests sent before are re-checked against this setting before a process starts.")}</span>
        </span>
        <span className="sk-switch">
          <input type="checkbox" checked={settings?.python_enabled === false} disabled={!settings}
            aria-disabled={saving} aria-busy={saving} aria-label={t("禁用自由 Python", "Disable free Python")}
            onChange={event => { if (!saving) void setPython(!event.target.checked); }} />
          <span className="sk-switch__track" aria-hidden="true" />
        </span>
      </label>
      <div className="sk-hint">{t("关闭时沿用已验证的执行能力。", "When off, the verified execution capability applies.")}</div>
      {error && <p role="alert">{error}</p>}
    </div></div>
  </>;
}

/** Where an effective value comes from, in the words the interface uses. */
function sourceLabel(code: string, t: Translate) {
  switch (code) {
    case "saved": return t("本机已保存连接", "Saved connection");
    case "env_file": return t("项目配置文件", "Project config file");
    case "environment": return t("环境变量", "Environment variable");
    case "explicit": return t("启动时指定", "Set at launch");
    case "omitted": return t("未单独设置", "Not set");
    case "purpose_default": return t("用途默认", "Purpose default");
    case "model_profile": return t("模型资料", "Model profile");
    case "window": return t("按有效窗口与预留计算", "Computed from window and reserve");
    case "unknown": return t("未知", "Unknown");
    default: return code;
  }
}

function ModelPane({ t, settings, onSaved }: { t: Translate; settings?: Settings; onSaved: (settings: Settings) => void }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "ok" | "err"; text: string }>();
  const [showEffective, setShowEffective] = useState(false);
  const fields: [string, string, string][] = [
    ["base_url", t("连接地址", "Base URL"), "https://"], ["model", t("模型 ID", "Model ID"), ""],
    ["api_key", "API Key", ""], ["reasoning_effort", t("推理程度", "Reasoning effort"), t("留空由服务决定", "Blank: decided by the service")],
    ["review_reasoning_effort", t("审核推理覆盖", "Review reasoning override"), t("留空沿用推理程度", "Blank: same as reasoning effort")],
    ["context_tokens", t("上下文窗口", "Context window"), t("默认", "Default")],
    ["max_input_tokens", t("最大输入 token", "Max input tokens"), t("默认", "Default")],
    ["max_output_tokens", t("单次最大输出", "Max output per call"), t("默认", "Default")],
  ];
  const input = ([key, label, placeholder]: [string, string, string], mono = false) => <Field key={key} label={label}>
    <input className={`sk-input${mono ? " sk-input--mono" : ""}`} name={key} aria-label={label} placeholder={placeholder || undefined}
      autoComplete="off" spellCheck={false} type={key === "api_key" ? "password" : "text"} defaultValue={settings?.editable?.[key] ?? ""} />
  </Field>;
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setMessage(undefined);
    const draft = Object.fromEntries(Array.from(new FormData(event.currentTarget), ([key, value]) => [key, String(value)]));
    try {
      onSaved((await api.saveSettings(draft)).settings);
      setMessage({ kind: "ok", text: t("连接测试通过，已保存", "Connection verified and saved") });
    } catch (error) { setMessage({ kind: "err", text: errorText(error, t) }); }
    finally { setBusy(false); }
  }
  const labels: Record<string, string> = Object.fromEntries(fields.map(([key, label]) => [key, label]));
  return <>
    <h3>{t("模型连接", "Model connection")}</h3>
    <p className="sk-settings__desc">{t("已有有效连接时，新配置测试通过才会替换。", "When a working connection exists, a new one replaces it only after passing the test.")}</p>
    <div className="sk-form" style={{ marginTop: 16 }}>
      {settings?.configured ? <div className="sk-hint" style={{ margin: "-8px 0 0" }}><Icon name="check-c" />
        {" "}<b className="sz-emphasis">{t("生效来源", "Active source")}</b> {settings.model}</div> :
        <div className="sk-notice sk-notice--warn"><Icon name="alert" /><div><b>{t("尚未连接模型", "No model connected")}</b></div></div>}
      <form className="sk-form" onSubmit={event => void save(event)}>
        {input(fields[0], true)}
        <div className="sk-grid2">{input(fields[1], true)}
          <Field label={fields[2][1]}>
            <input className="sk-input" name="api_key" aria-label={fields[2][1]} type="password" autoComplete="off"
              placeholder={settings?.configured ? t("已保存，留空则沿用", "Saved; leave blank to keep") : undefined}
              defaultValue={settings?.editable?.api_key ?? ""} />
            {settings?.configured && <div className="sk-hint"><Icon name="check-c" /> {t("已保存。界面和导出都不显示明文。", "Saved. The key is never shown on screen or in exports.")}</div>}
          </Field></div>
        <div className="sk-grid2">{input(fields[3])}{input(fields[4])}</div>
        <div className="sk-grid2" style={{ gridTemplateColumns: "repeat(3, minmax(0, 1fr))" }}>
          {input(fields[5])}{input(fields[6])}{input(fields[7])}</div>
        <div className="sz-acts">
          <button type="submit" className="sk-btn sk-btn--primary" disabled={busy}>
            {busy && <Icon name="loader" className="sk-spin" />}{busy ? t("正在测试…", "Testing…") : t("测试并保存", "Test and save")}</button>
          {message && (message.kind === "ok" ?
            <span role="status" className="sk-hint"><Icon name="check-c" /> {message.text}</span> :
            <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{message.text}</div></div>)}
        </div>
      </form>
      {settings?.fields && <>
        <button type="button" className="sk-link" style={{ justifySelf: "start" }} aria-expanded={showEffective}
          onClick={() => setShowEffective(!showEffective)}>{showEffective ? t("收起", "Hide") :
            t("查看逐字段的生效值与来源", "Show effective values and sources by field")}</button>
        {showEffective && <div className="sk-table-wrap sz-effective"><table className="sk-table sk-table--compact">
          <thead><tr><th>{t("字段", "Field")}</th><th>{t("生效值", "Effective value")}</th><th>{t("来源", "Source")}</th></tr></thead>
          <tbody>{Object.entries(settings.fields).map(([key, field]) => {
            const names: Record<string, string> = { ...labels, analysis_reasoning: t("分析推理", "Analysis reasoning"),
              review_reasoning: t("审核推理", "Review reasoning") };
            return <tr key={key}><td>{names[key] || key}</td>
              <td className="sk-mono">{key === "api_key" ? t("已配置", "Configured") : scalar(field.value)}</td>
              <td className="is-muted">{sourceLabel(field.source, t)}</td></tr>;
          })}</tbody>
        </table></div>}
      </>}
    </div>
  </>;
}

export function SettingsPanel({ close, t, settings, onSaved, theme, setTheme, language, setLanguage, sendMode, setSendMode }: PanelProps & {
  settings?: Settings; onSaved: (settings: Settings) => void;
  theme: Theme; setTheme: (theme: Theme) => void;
  language: Language; setLanguage: (language: Language) => void;
  sendMode: SendMode; setSendMode: (mode: SendMode) => void;
}) {
  const [pane, setPane] = useState("appearance");
  const panes: [string, string, string][] = [
    ["appearance", "sun", t("外观与语言", "Appearance & language")], ["run", "play", t("运行与发送", "Run & send")],
    ["model", "key", t("模型连接", "Model connection")], ["data", "folder", t("数据位置", "Data location")],
    ["about", "info", t("关于", "About")]];
  return <Modal id="settings" title={t("设置", "Settings")} size="settings" t={t} close={close}>
    <div className="sk-settings">
      <nav className="sk-settings__nav" aria-label={t("设置分类", "Settings sections")}>
        {panes.map(([id, icon, label]) => <button key={id} type="button" className={`sk-row${pane === id ? " is-active" : ""}`}
          aria-current={pane === id ? "page" : undefined} onClick={() => setPane(id)}>
          <Icon name={icon} /><span className="sk-row__title">{label}</span></button>)}
      </nav>
      <div className="sk-settings__pane">
        {pane === "appearance" && <Appearance t={t} theme={theme} setTheme={setTheme} language={language} setLanguage={setLanguage} />}
        {pane === "run" && <Run t={t} sendMode={sendMode} setSendMode={setSendMode} settings={settings} onSaved={onSaved} />}
        {pane === "model" && <ModelPane t={t} settings={settings} onSaved={onSaved} />}
        {pane === "data" && <DataLocationPanel t={t} />}
        {pane === "about" && <div className="sk-about">
          <div className="sk-logo sz-about-logo"><Icon name="logo" className="ic-20" /></div>
          <div className="sk-about__name">StartZero</div>
          <div className="sk-about__ver">{t("V0.3 · 本机 Web", "V0.3 · Local web")}</div>
        </div>}
      </div>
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
  return <>
    <h3>{t("数据位置", "Data location")}</h3>
    <p className="sk-settings__desc">{t("项目、会话、待答卡、授权、附件和结果文件都保存在这里。",
      "Projects, chats, pending cards, grants, attachments and result files are all stored here.")}</p>
    <div className="sk-form">
      {value && <>
        <Field label={t("当前位置", "Current location")} hint={`${t("来源", "Source")}：${label}`}>
          <div className="sk-path"><Icon name="folder" /><span className="sk-path__val" data-tip={value.path}>{value.path}</span></div>
        </Field>
        {value.can_move && value.bytes !== null && <div className="sk-hint">{t("预计搬迁数据量", "Estimated data to move")} · {(value.bytes / (1024 * 1024)).toFixed(1)} MiB</div>}
        {value.restart_required && <div className="sk-notice sk-notice--info" role="status"><Icon name="info" /><div>
          {t("搬迁完成，请重新启动以使用以下位置。", "Move complete. Restart to use this location.")}<br />{value.target}</div></div>}
        {value.old_copy && <div className="sk-field"><label>{t("旧数据副本", "Previous data copy")}</label>
          <div className="sk-path"><Icon name="folder" /><span className="sk-path__val">{value.old_copy.path}</span>
            <span className="sk-badge">{t("可释放", "Reclaimable")} · {(value.old_copy.bytes / (1024 * 1024)).toFixed(1)} MiB</span>
            <button type="button" className="sk-btn sk-btn--text-danger sk-btn--sm" disabled={busy}
              onClick={() => void cleanup()}>{confirmCleanup ? t("确认清理旧副本", "Confirm cleanup") : t("清理…", "Clean up…")}</button></div>
          {confirmCleanup && <div className="sk-hint" role="status">{t("确认后将删除这个路径中的旧数据库和原件副本。",
            "Confirm to delete the previous database and original-file copies at this path.")}</div>}
        </div>}
        {value.can_move && <form className="sk-form" onSubmit={event => void submit(event)}>
          <Field label={t("新位置的绝对路径", "Absolute path to new location")}>
            <input className="sk-input sk-input--mono" aria-label={t("新位置的绝对路径", "Absolute path to new location")}
              value={path} required onChange={event => { setPath(event.target.value); setConfirm(false); }} />
          </Field>
          {value.path !== value.default && <button type="button" className="sk-link" style={{ justifySelf: "start" }}
            onClick={() => { setPath(value.default); setConfirm(false); }}>{t("使用默认位置", "Use the default location")}</button>}
          {confirm && <div className="sk-notice sk-notice--warn" role="status"><Icon name="triangle" /><div>
            {t("现有会话、答复和原件将复制到此目录。运行结束后可以重启使用新位置。",
              "Sessions, answers, and originals will be copied here. Restart after the move to use the new location.")}</div></div>}
          <div className="sz-acts"><button type="submit" className="sk-btn sk-btn--primary" disabled={busy || !path.trim()}>
            {busy ? t("正在搬迁", "Moving data") : confirm ? t("确认搬迁", "Confirm move") : t("更改数据位置", "Change location")}</button></div>
        </form>}
      </>}
      {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
    </div>
  </>;
}

/* ---------- upload ---------- */

function fileKind(name: string) {
  return /\.(sqlite3?|db)$/i.test(name) ? "db" : /\.xlsx?$/i.test(name) ? "file-grid" :
    /\.(jsonl?|ndjson)$/i.test(name) ? "file" : "file-text";
}

export function UploadPanel({ close, t, session, saved, replace, databasesOnly = false }: PanelProps & {
  session: string; saved: (source: Source) => void; replace?: Source; databasesOnly?: boolean;
}) {
  const [ticket, setTicket] = useState<Extract<ImportTicket, { status: "needs_sheet" }>>();
  const [fileName, setFileName] = useState("");
  const [fileSize, setFileSize] = useState("");
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const onlyDatabase = databasesOnly && !replace;
  const delimited = /\.(csv|tsv|txt)$/i.test(fileName);
  const pick = (files: FileList | null | undefined) => {
    const file = files?.[0];
    if (!file) return;
    if (input.current && files) input.current.files = files;
    setFileName(file.name);
    setFileSize(file.size ? `${(file.size / 1024).toFixed(1)} KB` : "");
  };
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      if (ticket) {
        saved(await api.selectSheet(session, ticket.ticket_id, String(form.get("worksheet"))));
      } else {
        const file = form.get("file");
        if (!(file instanceof File) || !file.name) { setError(t("请选择文件", "Choose a file")); return; }
        const params = new URLSearchParams();
        if (delimited) params.set("encoding", String(form.get("encoding")));
        if (form.get("delimiter")) params.set("delimiter", String(form.get("delimiter")));
        const imported = await api.upload(session, file, params, replace);
        if ("ticket_id" in imported) setTicket(imported);
        else saved(imported);
      }
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const database = /\.(sqlite3?|db)$/i.test(fileName);
  const title = ticket ? t("选择工作表", "Select worksheet") : replace ? t("上传新版本", "Upload new version") :
    onlyDatabase ? t("连接 SQLite 数据库", "Connect SQLite database") : t("上传文件", "Upload file");
  return <Modal id="upload-dialog" title={title} size="sm" t={t} busy={busy} close={() => { if (!busy) close(); }}>
    <form className="sz-dialog-form" onSubmit={event => void submit(event)}>
      <div className="sk-dialog__body">
        {ticket ? <>
          <Field label={t("工作表", "Worksheet")} hint={ticket.filename}>
            <Select label={t("工作表", "Worksheet")} name="worksheet" required defaultValue="" onChange={() => setError("")}
              options={[{ value: "", label: t("请选择工作表", "Select a worksheet"), disabled: true },
                ...ticket.worksheets.map(sheet => ({ value: sheet, label: sheet }))]} />
          </Field>
        </> : <>
          <Field label={onlyDatabase ? t("数据库文件", "Database file") : t("文件", "File")}>
            <input ref={input} id="upload" className="sz-file-input" type="file" name="file"
              accept={onlyDatabase ? ".sqlite,.sqlite3,.db" : fileTypes}
              onChange={event => pick(event.currentTarget.files)} />
            {fileName ? <div className="sk-upload"><Icon name={fileKind(fileName)} /><div className="sk-upload__body">
              <div className="sk-upload__name">{fileName}</div>
              <div className="sk-upload__meta">{[fileSize, replace ? t("将替换当前版本", "Replaces the current version") : ""].filter(Boolean).join(" · ")}</div>
            </div>
              <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => input.current?.click()}>{t("更换", "Change")}</button></div> :
              <label className={`sk-dropzone${over ? " is-over" : ""}`} htmlFor="upload"
                onDragOver={event => { event.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
                onDrop={event => { event.preventDefault(); setOver(false); pick(event.dataTransfer.files); }}>
                <Icon name="upload" /><b>{onlyDatabase ? t("选择数据库文件，或拖到这里", "Choose a database file or drop it here") :
                  t("选择文件，或拖到这里", "Choose a file or drop it here")}</b>
                <span>{onlyDatabase ? t("支持 SQLite（.sqlite、.sqlite3、.db）", "SQLite (.sqlite, .sqlite3, .db)") :
                  t("支持 Excel（.xlsx）、CSV、TSV、TXT、JSON、JSONL 和 SQLite", "Excel (.xlsx), CSV, TSV, TXT, JSON, JSONL and SQLite")}</span>
              </label>}
          </Field>
          {delimited && <div className="sk-grid2">
            <Field label={t("编码", "Encoding")}>
              <Select label={t("编码", "Encoding")} name="encoding" defaultValue="utf-8" onChange={() => setError("")}
                options={[{ value: "utf-8", label: "UTF-8" }, { value: "gb18030", label: "GB18030" }]} />
            </Field>
            <Field label={t("分隔符", "Delimiter")}>
              <Select label={t("分隔符", "Delimiter")} name="delimiter" defaultValue="" onChange={() => setError("")}
                options={[{ value: "", label: t("按扩展名", "By extension") }, { value: "comma", label: t("逗号", "Comma") },
                  { value: "tab", label: t("制表符", "Tab") }, { value: "semicolon", label: t("分号", "Semicolon") }]} />
            </Field>
          </div>}
        </>}
        {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
      </div>
      <div className="sk-dialog__foot">
        <button type="button" className="sk-btn sk-btn--ghost" disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
        <button type="submit" className="sk-btn sk-btn--primary" disabled={busy}>{ticket ? t("继续导入", "Continue import") :
          database ? t("导入并授权此会话查询", "Import and allow queries in this session") : t("确认导入", "Import")}</button>
      </div>
    </form>
  </Modal>;
}

/* ---------- sources ---------- */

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
  const grain = t("数据粒度", "Row grain");
  const meaning = t("含义", "Meaning");
  return <Disclosure label={t("编辑来源说明", "Edit source description")}>
      {conflict && <div className="sk-notice" role="status"><Icon name="triangle" /><div>
        <p>{t(`当前保存版本 v${existing?.revision ?? 0}。已保留你的修改，请核对后保存。`,
          `Current saved revision v${existing?.revision ?? 0}. Your edits are kept. Check them before saving.`)}</p>
        {existing?.grain && <p>{existing.grain}</p>}
        {Object.entries(existing?.columns ?? {}).map(([column, fields]) => <p key={column}>
          {[column, fields.meaning, fields.unit].filter(Boolean).join(" · ")}</p>)}
      </div></div>}
      <form className="sk-form" style={{ marginTop: conflict ? 12 : 0 }} onSubmit={event => void submit(event)}>
        <Field label={grain}>
          <input className="sk-input" name="grain" aria-label={grain} disabled={busy} value={draft.grain}
            onChange={event => setDraft({ ...draft, grain: event.target.value })} />
        </Field>
        {data.columns.map((column, index) => <div key={index}>
          <div className="sk-section-t">{column}</div>
          <div className="sk-grid2">
            <Field label={meaning}>
              <input className="sk-input" name={`meaning-${index}`} aria-label={meaning} disabled={busy}
                value={draft.columns[column]?.meaning ?? ""} onChange={event => change(column, "meaning", event.target.value)} />
            </Field>
            <Field label={t("单位", "Unit")}>
              <input className="sk-input" name={`unit-${index}`} aria-label={t("单位", "Unit")} disabled={busy}
                value={draft.columns[column]?.unit ?? ""} onChange={event => change(column, "unit", event.target.value)} />
            </Field>
          </div>
        </div>)}
        <div className="sz-acts">
          <button type="submit" className="sk-btn sk-btn--secondary" disabled={busy}>{t("保存说明", "Save description")}</button>
          {message && <span role="status" className="sk-hint">{message}</span>}
        </div>
      </form>
  </Disclosure>;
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
      const statement = { name: prior?.name ?? String(form.get("name")),
        sql: String(form.get("sql")), parameters: String(form.get("parameters")) || "[]", expected_version: prior?.version };
      const key = JSON.stringify([database, statement]);
      if (pending.current?.key !== key) pending.current = { key, command: crypto.randomUUID() };
      const snapshot = await api.querySQLite(session, database, { command_id: pending.current.command, ...statement });
      pending.current = null;
      saved(snapshot.ref);
    } catch (error) {
      setError(error instanceof SyntaxError ? t("绑定参数须为合法 JSON", "Enter valid JSON for the bound parameters") :
        errorText(error, t));
    }
    finally { setBusy(false); }
  }
  const snapshot = t("保存查询快照", "Save query snapshot");
  const name = t("快照名称", "Snapshot name");
  const sql = t("只读 SQL", "Read-only SQL");
  const bound = t("绑定参数（JSON 数组或对象）", "Bound parameters (JSON array or object)");
  return <form className="sk-sql sz-sql-form" onSubmit={query} onChange={() => { if (!busy) pending.current = null; }}>
    <Field label={snapshot}>
      <Select label={snapshot} value={target} onChange={setTarget} options={[
        { value: "", label: t("新建快照", "New snapshot") },
        ...sources.filter(source => source.format === "sqlite-snapshot").map(source => ({ value: source.ref,
          label: `${t("刷新", "Refresh")} ${source.name} v${source.version}` }))]} />
    </Field>
    {!prior && <Field label={name}>
      <input className="sk-input" name="name" aria-label={name} required maxLength={128} />
    </Field>}
    <Field label={sql}>
      <textarea className="sk-input sk-input--mono sk-sql__text" name="sql" aria-label={sql} required rows={4} spellCheck={false} />
    </Field>
    <Field label={bound}>
      <input className="sk-input sk-input--mono" name="parameters" aria-label={bound} placeholder="[]" />
    </Field>
    {error && <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{error}</div></div>}
    <div className="sk-sql__acts">
      <button type="submit" className="sk-btn sk-btn--primary sk-btn--sm" disabled={busy}>
        {busy ? t("查询中", "Querying") : t("执行并保存", "Run and save")}</button>
      <span className="sk-hint">{t("只受理单条读取查询，结果量有上限。", "Single read-only queries only; result size is capped.")}</span>
    </div>
  </form>;
}

export function SourcesPanel({ close, t, sources, selected, session, changed, replace }: PanelProps & {
  sources: Source[]; selected: string; session: string; changed: () => void; replace: (source: Source) => void;
}) {
  // Opened without a choice, the first source is shown rather than an empty panel.
  const [ref, select] = useState(selected || sources[0]?.ref || "");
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
      setConfirm(false);
      reload(value => value + 1);
      changed();
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const version = t("来源版本", "Source version");
  const rows = t("预览行数", "Preview rows");
  return <Modal id="source-details" title={t("会话来源", "Session sources")} size="lg" t={t} busy={busy}
    close={() => { if (!busy) close(); }}>
    <div className="sk-dialog__body sk-source-body">
      {!sources.length ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon"><Icon name="inbox" /></div>
        <div className="sk-state__title">{t("尚无数据来源", "No sources yet")}</div>
      </div> : <>
        <Field label={version}>
          <Select label={version} value={ref} onChange={value => { select(value); setConfirm(false); }} options={[
            { value: "", label: t("请选择", "Select") },
            ...sources.map(source => ({ value: source.ref, label: `${source.name} v${source.version}${source.worksheet ? ` · ${source.worksheet}` : ""}${source.readable ? "" : t(" · 已撤销读取", " · Revoked")}` }))]} />
        </Field>
        {detail && detail.ref === ref && readable && (detail.format === "sqlite" ? <>
          <div className="sk-source-card"><Icon name="db" /><div className="sk-source-card__body">
            <div className="sk-source-card__name">{detail.filename}</div>
            <div className="sk-source-card__meta">{t("SQLite 数据库 · 只读查询", "SQLite database · read-only queries")}</div>
          </div></div>
          <SQLiteQueryForm key={ref} session={session} database={ref} sources={sources} t={t}
            saved={snapshot => { select(snapshot); changed(); }} />
        </> : <>
          <div className="sk-source-card"><Icon name={fileKind(detail.filename)} /><div className="sk-source-card__body">
            <div className="sk-source-card__name">{detail.filename}{detail.worksheet ? ` · ${detail.worksheet}` : ""}</div>
            <div className="sk-source-card__meta">{t(`预览 ${detail.rows.length} 行／共 ${detail.row_count} 行 × ${detail.columns.length} 列`,
              `Showing ${detail.rows.length} of ${detail.row_count} rows × ${detail.columns.length} columns`)}</div>
          </div>
            <Select small label={rows} value={String(limit)} onChange={value => setLimit(Number(value))}
                options={Array.from({ length: 50 }, (_, index) => ({ value: String(index + 1), label: String(index + 1) }))} />
          </div>
          {detail.note && <p className="sk-hint" style={{ marginTop: 8 }}>{detail.note}</p>}
          {Boolean(detail.table_info?.missing_formula_caches) && <p className="sk-hint" style={{ marginTop: 8 }}>
            {t("未缓存的公式值在预览中显示为空。", "Formulas with no cached value appear blank in the preview.")}</p>}
          {detail.table_info?.layout && (() => {
            const info = detail.table_info.layout;
            return <div className="sk-hint" style={{ marginTop: 8 }}>
              {info.possible_month_sheet && <div>{t("可能为分月表", "Possible monthly sheet")} · {info.possible_month_sheet}</div>}
              {info.incomplete_header && <div>{t("表头可能缺名的列", "Possible blank headings in columns")} · {info.incomplete_header.join(", ")}</div>}
              {(info.possible_header_rows || info.sum_matches || info.single_cell_rows || info.possible_total_rows || info.possible_notes) && <>
                <div>{t("抽查首尾各至多 6 条、前 12 列。表头下首条为 1，未自动排除。", "Sampled up to 6 rows at each end and 12 columns. First data row is 1. No exclusions.")}</div>
                {info.possible_header_rows && <div>{t("可能的表头行", "Possible header rows")} · {info.possible_header_rows.join(", ")}</div>}
                {info.single_cell_rows && <div>{t("只有一个非空单元格的行", "Rows with one populated cell")} · {info.single_cell_rows.join(", ")}</div>}
                {info.sum_matches && <div>{t("样本值与前几项之和相等，不能据此认定为合计行", "A sample value matches the preceding sum. This does not establish a total row.")}
                  {" · "}{info.sum_matches.map(([row, col]) => t(`第 ${row} 行第 ${col} 列`, `row ${row}, column ${col}`)).join(" / ")}</div>}
                {info.possible_total_rows && <div>{t("可能的合计行", "Possible total rows")} · {info.possible_total_rows.join(", ")}</div>}
                {info.possible_notes && <div>{t("可能的注释行", "Possible notes in rows")} · {info.possible_notes.join(", ")}</div>}
              </>}
              {info.merged_ranges && <div>{t("合并区域示例", "Merged ranges (examples)")} · {info.merged_ranges.join(", ")}</div>}
              {info.merges_unchecked && <div>{t("未检查合并范围", "Merged ranges not checked")}</div>}
              {info.missing_formula_cells && <div>{t("缺公式结果示例", "Missing formula results (examples)")} · {info.missing_formula_cells.join(", ")}</div>}
              {info.filled_cells && <div>{t("填色示例，含义待核", "Cell fills with unknown meaning (examples)")} · {info.filled_cells.join(", ")}</div>}
            </div>;
          })()}
          <DataTable alignNumbers columns={detail.columns} rows={detail.rows} className="sz-source-preview" />
          {Boolean(detail.dtypes?.length) && <Disclosure label={t("字段类型与空值", "Column types and blanks")}>
            <DataTable compact format columns={[t("字段", "Column"), t("解析类型", "Parsed type"), t("空值", "Blanks")]}
              rows={detail.dtypes?.map(column => [column.name, typeLabel(column.dtype, t),
                column.non_null === undefined ? null : detail.row_count - column.non_null]) || []} />
          </Disclosure>}
          <DescriptionForm data={detail} session={session} t={t} saved={() => reload(value => value + 1)} />
        </>)}
        {confirm && <p role="status" className="sk-hint" style={{ marginTop: 12 }}>{t("此会话将无法再读取该文件。已交付的分析结果和已存报告仍可查看。",
          "This chat will lose access to the file. Delivered results and saved reports remain available.")}</p>}
      </>}
      {error && <div className="sk-notice sk-notice--err" role="alert" style={{ marginTop: 12 }}><Icon name="alert" /><div>{error}</div></div>}
    </div>
    {sources.length > 0 && detail && detail.ref === ref && readable && <div className="sk-dialog__foot">
      {detail.format !== "sqlite-snapshot" && <button type="button" className="sk-btn sk-btn--secondary" disabled={busy}
        onClick={() => replace(detail)}>{t("上传新版本", "Upload new version")}</button>}
      <button type="button" className={`sk-btn sk-btn--sm ${confirm ? "sk-btn--danger" : "sk-btn--ghost sk-btn--text-danger"}`}
        disabled={busy || !target?.source_id} onClick={() => void revoke()}>
        {confirm ? t("确认移除", "Confirm removal") : t("从此会话移除", "Remove from this session")}</button>
    </div>}
  </Modal>;
}

/* ---------- data space ---------- */

function fileStatus(status: string, t: Translate) {
  const labels: Record<string, string> = { available: t("可读", "Available"), deleted: t("源文件已删除", "Source file deleted"), revoked: t("已撤销读取", "Revoked"),
    missing: t("原文件缺失", "Original file missing"), corrupt: t("原文件损坏", "Original file damaged") };
  return labels[status] || status;
}

function fileKindLabel(name: string) {
  return /\.(sqlite3?|db)$/i.test(name) ? "SQLite" : /\.xlsx?$/i.test(name) ? "Excel" :
    /\.(jsonl?|ndjson)$/i.test(name) ? "JSON" : "CSV";
}

export function DataSpaceList({ files, fileId, select, t }: {
  files?: PersonalFile[]; fileId: string; select: (id: string) => void; t: Translate;
}) {
  if (!files) return <>
    <div className="sk-list__label">{t("最近", "Recent")}</div>
    {Array.from({ length: 5 }, (_, index) => <div className="sk-skel-row" key={index}>
      <span className="sk-skel" /><span className="sk-skel" style={{ width: "64%" }} /></div>)}
  </>;
  // The canvas owns the empty state; the list says nothing rather than repeat it.
  if (!files.length) return null;
  return <>
    <div className="sk-list__label">{t("最近", "Recent")}</div>
    {files.map(file => {
      const latest = file.versions[0];
      const active = file.file_id === fileId;
      return <div className={`sk-row${active ? " is-active" : ""}`} key={file.file_id}>
        <button type="button" className="sk-row__btn" aria-label={`${latest.filename} v${latest.version}`}
          aria-current={active ? "page" : undefined} onClick={() => select(file.file_id)}>
          <Icon name={fileKind(latest.filename)} /><span className="sk-row__title">{latest.filename}</span>
        </button>
        <span className="sk-row__count">v{latest.version}</span>
        {latest.status !== "available" && <span className="sk-row__status sz-warn"
          data-tip={fileStatus(latest.status, t)}><Icon name="ban" className="ic-14" /></span>}
      </div>;
    })}
  </>;
}

export type Introduction = {
  command: string; file: string; version: string; worksheet: string | null; target: string;
};
type FileActions = {
  sessions: Session[]; projects: Project[]; current: string; introduce: (selection: Introduction) => Promise<void>; changed: () => void;
};

/** 「文件 / 已存报告」 in the data space's sidebar; the count on a tab is how many items that tab holds. */
export function SpaceTabs({ tab, files, reports, select, t }: {
  tab: "files" | "reports"; files: number; reports: number; select: (tab: "files" | "reports") => void; t: Translate;
}) {
  return <div className="sk-list__seg sk-seg">
    {([["files", t("文件", "Files"), files], ["reports", t("已存报告", "Reports"), reports]] as const).map(([id, label, count]) =>
      <button type="button" key={id} className={`sk-seg__tab${tab === id ? " is-active" : ""}`} aria-pressed={tab === id}
        onClick={() => select(id)}>{label}<span className="sk-seg__count">{count}</span></button>)}
  </div>;
}

export function DataSpace({ t, upload, files, loadError, fileId, select, ...actions }: FileActions & {
  t: Translate; upload: () => void; files?: PersonalFile[]; loadError?: Error; fileId: string; select: (id: string) => void;
}) {
  const file = files?.find(item => item.file_id === fileId);
  const filesLabel = t("文件列表", "Files");
  const uploadButton = <IconButton icon="upload" label={t("上传文件", "Upload file")} action={upload} />;
  return <>
    <header className="sk-head">
      <span>{t("数据空间", "Data space")}</span><span className="sk-sep">/</span>
      {file ? <><button type="button" className="sk-head__link" onClick={() => select("")}>{filesLabel}</button>
        <span className="sk-sep">/</span><span className="sk-head__title">{file.versions[0].filename}</span></> :
        <span className="sk-head__title">{filesLabel}</span>}
      <span className="sk-spacer" />
      {uploadButton}
    </header>
    <div className="sk-scroll"><div className={`sk-page${file ? " sk-page--narrow" : ""}`}>
      {loadError ? <div className="sk-state sk-state--sm">
        <div className="sk-state__icon sz-err"><Icon name="alert" /></div>
        <div className="sk-state__title">{t("文件列表加载失败", "Could not load files")}</div>
        <div className="sk-state__desc">{errorText(loadError, t)}</div>
        <button type="button" className="sk-btn sk-btn--secondary" onClick={actions.changed}>{t("重试", "Retry")}</button>
      </div> : file ? <PersonalPreview key={file.file_id} file={file} t={t} {...actions} /> :
        !files ? <div className="sk-state sk-state--sm">
          <div className="sk-state__icon"><Icon name="loader" className="sk-spin" /></div>
          <div className="sk-state__title">{t("正在加载文件", "Loading files")}</div>
        </div> : !files.length ? <div className="sk-state sk-state--sm">
          <div className="sk-state__icon"><Icon name="inbox" /></div>
          <div className="sk-state__title">{t("还没有文件", "No files yet")}</div>
          <div className="sk-state__desc">{t("上传 Excel、CSV 或 JSON 文件，加入会话后即可分析。",
            "Upload an Excel, CSV or JSON file, then add it to a chat to analyze.")}</div>
          <button type="button" className="sk-btn sk-btn--primary" onClick={upload}><Icon name="upload" />
            {t("上传文件", "Upload file")}</button>
        </div> : <>
          <div className="sk-page__bar">
            <h2 className="sk-page__title">{filesLabel}</h2>
            <span className="sk-hint">{t(`共 ${files.length} 个文件`, `${files.length} files`)}</span><span className="sk-spacer" />
            <button type="button" className="sk-btn sk-btn--secondary" onClick={upload}><Icon name="upload" />
              {t("上传文件", "Upload file")}</button>
          </div>
          <div className="sk-table-wrap sz-table-scroll"><table className="sk-table sz-file-table">
            <thead><tr><th>{t("文件名称", "Name")}</th><th>{t("版本", "Version")}</th><th>{t("状态", "Status")}</th></tr></thead>
            <tbody>{files.map(item => {
              const latest = item.versions[0];
              return <tr key={item.file_id} onClick={() => select(item.file_id)} style={{ cursor: "pointer" }}>
                <td><div className="sk-fname"><Icon name={fileKind(latest.filename)} /><span>
                  <button type="button" className="sz-cell-link" onClick={event => { event.stopPropagation(); select(item.file_id); }}>
                    {latest.filename}</button>
                  <span className="sk-fname__sub">{fileKindLabel(latest.filename)}{item.versions.length > 1 ?
                    ` · ${t(`${item.versions.length} 个版本`, `${item.versions.length} versions`)}` : ""}</span>
                </span></div></td>
                <td>v{latest.version}</td>
                <td><span className={`sk-badge${latest.status !== "available" ? " sk-badge--warn" : ""}`}>{fileStatus(latest.status, t)}</span></td>
              </tr>;
            })}</tbody>
          </table></div>
        </>}
    </div></div>
  </>;
}

function PersonalPreview({ file, t, sessions, projects, current, introduce, changed }: { t: Translate } & FileActions & { file: PersonalFile }) {
  const [id, setId] = useState(file.versions[0].file_version_id);
  const [worksheet, setWorksheet] = useState("");
  const [limit, setLimit] = useState(10);
  const [page, setPage] = useState<Page>();
  const [error, setError] = useState("");
  const [target, setTarget] = useState(current);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<false | "delete" | "revoke">(false);
  const [deleted, setDeleted] = useState("");
  const [revoked, setRevoked] = useState("");
  const pending = useRef<{ key: string; command: string } | null>(null);
  const version = file.versions.find(item => item.file_version_id === id);
  const sheet = worksheet || version?.worksheets[0] || "";
  const status = deleted === id ? "deleted" : revoked === id ? "revoked" : version?.status;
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

  async function update(kind: "bind" | "revoke" | "delete") {
    const key = JSON.stringify([kind, id, sheet, target]);
    if (pending.current?.key !== key) pending.current = { key, command: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      if (kind !== "bind") {
        await (kind === "delete" ? api.deleteVersion : api.revokeVersion)(file.file_id, id, pending.current.command);
        (kind === "delete" ? setDeleted : setRevoked)(id);
        setConfirming(false);
        changed();
      } else {
        await introduce({ command: pending.current.command, file: file.file_id, version: id, worksheet: sheet || null, target });
      }
      pending.current = null;
    } catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const versionLabel = t("版本", "Version");
  const targetLabel = t("目标会话", "Target session");
  return <>
    <div className="sk-detail__head">
      <h2 className="sk-detail__title">{version?.filename}</h2>
      <span className="sk-badge">{fileKindLabel(version?.filename ?? "")}</span>
      {status && status !== "available" && <span className="sk-badge sk-badge--warn">{fileStatus(status, t)}</span>}
      <span className="sk-spacer" />
      <button type="button" className="sk-btn sk-btn--primary" disabled={busy || status !== "available"}
        onClick={() => void update("bind")}>{t("加入会话", "Add to session")}</button>
    </div>
    <div className="sk-detail__filters">
      <Field label={versionLabel}>
        <Select label={versionLabel} value={id}
          onChange={value => { setId(value); setWorksheet(""); setConfirming(false); }}
          options={file.versions.map(item => ({ value: item.file_version_id,
            label: `v${item.version} · ${fileStatus(item.status, t)}` }))} />
      </Field>
      {Boolean(version) && version!.worksheets.length > 1 && <Field className="sk-field--ws" label={t("工作表", "Worksheet")}>
        <Select label={t("工作表", "Worksheet")} value={sheet} onChange={setWorksheet}
          options={version!.worksheets.map(name => ({ value: name, label: name }))} />
      </Field>}
      <Field className="sk-field--target" label={t("加入目标会话", "Target chat")}>
        <Select label={targetLabel} value={target} onChange={setTarget} options={[
          { value: "", label: t("新会话", "New session") },
          ...sessions.map(session => {
            const project = projects.find(item => item.project_id === session.project_id);
            return { value: session.session_id, label: `${project ? `${project.name} / ` : ""}${session.title || session.session_id}` };
          })]} />
      </Field>
      <Field className="sk-field--rows" label={t("预览行数", "Preview rows")}>
        <Select small label={t("预览行数", "Preview rows")} value={String(limit)} onChange={value => setLimit(Number(value))}
          options={Array.from({ length: 50 }, (_, index) => ({ value: String(index + 1), label: String(index + 1) }))} />
      </Field>
    </div>
    {status && status !== "available" && <div className="sk-notice sk-notice--err" role="status"><Icon name="ban" /><div>
      <b>{fileStatus(status, t)}</b>　{t("此版本不可预览，也不能再加入会话。", "This version cannot be previewed or added to a chat.")}</div></div>}
    {page && status === "available" && <>
      <div className="sk-section-t" style={{ marginTop: 16 }}>{t("预览", "Preview")}</div>
      <p role="status" className="sk-hint" style={{ marginBottom: 8 }}>{t(`显示 ${page.rows.length} 行，共 ${page.row_count} 行`,
        `Showing ${page.rows.length} of ${page.row_count} rows`)}</p>
      <DataTable className="sz-asset-list" columns={page.columns} rows={page.rows} />
      {page.note && <p className="sk-hint" style={{ marginTop: 8 }}>{page.note}</p>}
    </>}
    <div className="sk-two" style={{ marginTop: 16 }}>
      <div><div className="sk-section-t">{t("读取范围", "Read scope")}</div>
        <div className="sk-note"><Icon name="info" /><div>{t("预览不会授予任何会话读取权限。加入后只开放所选工作表，工作簿其他内容不在范围内。",
          "Previewing grants no chat any read access. Adding opens only the selected worksheet; the rest of the workbook stays out of scope.")}</div></div>
      </div>
      <div><div className="sk-section-t">{t("版本", "Versions")}</div><div className="sk-stack">
        {file.versions.map(item => <div key={item.file_version_id} className={`sk-path${item.file_version_id === id ? " is-on" : ""}`}>
          <Icon name={fileKind(item.filename)} />
          <span className="sk-path__val sk-path__name">v{item.version} · {fileStatus(deleted === item.file_version_id ? "deleted" : revoked === item.file_version_id ? "revoked" : item.status, t)}</span>
          {item.status !== "deleted" && deleted !== item.file_version_id && <button type="button"
            className="sk-btn sk-btn--text-danger sk-btn--sm" disabled={busy} onClick={() => {
              setId(item.file_version_id); setWorksheet(""); setConfirming("delete");
            }}>{t("删除原件…", "Delete source…")}</button>}
          {item.status !== "deleted" && deleted !== item.file_version_id && item.status !== "revoked" && revoked !== item.file_version_id && <button type="button"
            className="sk-btn sk-btn--text-danger sk-btn--sm" disabled={busy} onClick={() => {
              setId(item.file_version_id); setWorksheet(""); setConfirming("revoke");
            }}>{t("撤销读取…", "Revoke…")}</button>}
        </div>)}
      </div></div>
    </div>
    {error && <div className="sk-notice sk-notice--err" role="alert" style={{ marginTop: 12 }}><Icon name="alert" /><div>{error}</div></div>}
    {confirming && version && <Modal id="revoke-version" size="sm" t={t} busy={busy}
      title={confirming === "delete" ? t(`删除原件 v${version.version}？`, `Delete original v${version.version}?`) : t(`撤销 v${version.version} 的读取权限？`, `Revoke read access to v${version.version}?`)}
      close={() => { if (!busy) setConfirming(false); }}>
      <div className="sk-dialog__body"><p>{t("所有会话将无法再读取该原件版本。已交付的分析结果和已存报告仍可查看。", "All chats will lose access to this version. Delivered results and saved reports remain available.")}</p></div>
      <div className="sk-dialog__foot">
        <button type="button" className="sk-btn sk-btn--ghost" data-autofocus disabled={busy} onClick={() => setConfirming(false)}>
          {t("取消", "Cancel")}</button>
        <button type="button" className="sk-btn sk-btn--danger" disabled={busy} onClick={() => void update(confirming)}>
          {confirming === "delete" ? t("确认删除", "Delete") : t("确认撤销", "Revoke")}</button>
      </div>
    </Modal>}
  </>;
}

/* ---------- picker: add a saved data-space file to this chat ---------- */

export function PickPanel({ close, t, session, introduce, upload }: PanelProps & {
  session: string; introduce: (selection: Introduction) => Promise<void>; upload: () => void;
}) {
  const [files, setFiles] = useState<PersonalFile[]>();
  const [error, setError] = useState("");
  const [attempt, retry] = useState(0);
  const [fileId, setFileId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [worksheet, setWorksheet] = useState("");
  const [preview, setPreview] = useState<Page>();
  const [previewError, setPreviewError] = useState("");
  const [failureText, setFailureText] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<{ key: string; command: string } | null>(null);
  useEffect(() => {
    let live = true;
    setError("");
    api.personal().then(list => { if (live) setFiles(list); }).catch(error => { if (live) setError(errorText(error, t)); });
    return () => { live = false; };
  }, [attempt, t]);
  const file = files?.find(item => item.file_id === fileId);
  // The latest version is selected with the file; its first worksheet unless another is chosen.
  const version = file?.versions.find(item => item.file_version_id === (versionId || file.versions[0]?.file_version_id));
  const sheet = worksheet || version?.worksheets[0] || "";
  const readable = Boolean(version && version.status === "available");
  useEffect(() => {
    setPreview(undefined);
    setPreviewError("");
    if (!version || !readable) return;
    let live = true;
    api.personalPreview(fileId, version.file_version_id, sheet, 5).then(value => { if (live) setPreview(value); }).catch(error => {
      if (live) setPreviewError(errorText(error, t));
    });
    return () => { live = false; };
  }, [fileId, version, readable, sheet, t]);
  function choose(id: string) {
    setFileId(id);
    setVersionId("");
    setWorksheet("");
    setFailureText("");
  }
  async function add() {
    if (!file || !version) return;
    const key = JSON.stringify([file.file_id, version.file_version_id, sheet]);
    if (pending.current?.key !== key) pending.current = { key, command: crypto.randomUUID() };
    setBusy(true);
    setFailureText("");
    try {
      await introduce({ command: pending.current.command, file: file.file_id, version: version.file_version_id,
        worksheet: sheet || null, target: session });
    } catch (error) { setFailureText(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const versionLabel = t("版本", "Version");
  return <Modal id="pick-file" title={t("从数据空间添加", "Add from data space")} size="lg" t={t} busy={busy}
    close={() => { if (!busy) close(); }}>
    <div className="sk-dialog__body sk-pick">
      <div className="sk-pick__list">
        {!files && !error && Array.from({ length: 5 }, (_, index) => <div className="sk-skel-row" key={index}>
          <span className="sk-skel" /><span className="sk-skel" style={{ width: "70%" }} /></div>)}
        {files?.map(item => {
          const latest = item.versions[0];
          const on = item.file_id === fileId;
          return <button type="button" className={`sk-pick__item${on ? " is-on" : ""}`} key={item.file_id}
            aria-pressed={on} onClick={() => choose(item.file_id)}>
            <Icon name={fileKind(latest.filename)} /><span className="sk-pick__name">{latest.filename}</span>
            <span className="sk-pick__meta">v{latest.version}</span>
          </button>;
        })}
      </div>
      <div className="sk-pick__main">
        {error ? <div className="sk-state sk-state--sm">
          <div className="sk-state__icon sz-err"><Icon name="alert" /></div>
          <div className="sk-state__title">{t("文件列表加载失败", "Could not load files")}</div>
          <div className="sk-state__desc">{error}</div>
          <button type="button" className="sk-btn sk-btn--secondary" onClick={() => retry(value => value + 1)}>{t("重试", "Retry")}</button>
        </div> : files && !files.length ? <div className="sk-state sk-state--sm">
          <div className="sk-state__icon"><Icon name="inbox" /></div>
          <div className="sk-state__title">{t("数据空间还没有文件", "No files in the data space yet")}</div>
          <button type="button" className="sk-btn sk-btn--secondary" onClick={upload}><Icon name="upload" />
            {t("上传文件", "Upload file")}</button>
        </div> : !file ? <div className="sk-state sk-state--sm">
          <div className="sk-state__desc">{t("从左侧选择一个文件，先预览再加入。", "Pick a file on the left to preview before adding.")}</div>
        </div> : <>
          <div className="sk-grid2" style={{ marginBottom: 12 }}>
            <Field label={versionLabel}>
              <Select label={versionLabel} value={version?.file_version_id ?? ""}
                onChange={value => { setVersionId(value); setWorksheet(""); }}
                options={file.versions.map(item => ({ value: item.file_version_id,
                  label: `v${item.version} · ${fileStatus(item.status, t)}` }))} />
            </Field>
            {version && version.worksheets.length > 1 && <Field label={t("工作表", "Worksheet")}>
              <Select label={t("工作表", "Worksheet")} value={sheet} onChange={setWorksheet}
                options={version.worksheets.map(name => ({ value: name, label: name }))} />
            </Field>}
          </div>
          {version && !readable && <div className="sk-notice sk-notice--err" role="status"><Icon name="ban" /><div>
            <b>{fileStatus(version.status, t)}</b>　{t("此版本不可预览，也不能再加入会话。", "This version cannot be previewed or added to a chat.")}</div></div>}
          {readable && (preview ? <>
            <DataTable className="sz-pick-preview" columns={preview.columns} rows={preview.rows} />
            {preview.note && <p className="sk-hint" style={{ marginTop: 8 }}>{preview.note}</p>}
          </> : previewError ? <div className="sk-notice sk-notice--err" role="alert"><Icon name="alert" /><div>{previewError}</div></div> :
            <p className="sk-hint" role="status">{t("正在读取预览…", "Loading preview…")}</p>)}
          <p className="sk-hint" style={{ marginTop: 8 }}>{t("预览不会授予任何会话读取权限。加入后只开放所选工作表，工作簿其他内容不在范围内。",
            "Previewing grants no chat any read access. Adding opens only the selected worksheet; the rest of the workbook stays out of scope.")}</p>
        </>}
        {failureText && <div className="sk-notice sk-notice--err" role="alert" style={{ marginTop: 12 }}><Icon name="alert" /><div>{failureText}</div></div>}
      </div>
    </div>
    <div className="sk-dialog__foot">
      <button type="button" className="sk-btn sk-btn--ghost" disabled={busy} onClick={close}>{t("取消", "Cancel")}</button>
      <button type="button" className="sk-btn sk-btn--primary" data-autofocus disabled={busy || !readable} onClick={() => void add()}>
        {busy ? t("正在加入", "Adding") : t("加入会话", "Add to chat")}</button>
    </div>
  </Modal>;
}
