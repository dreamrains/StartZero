export type Session = { session_id: string; created_at: string; title: string | null; project_id: string | null;
  parent_id: string | null; latest_answer_id: string | null;
  attention_id?: string | null; attention_state?: "failed" | "awaiting_confirmation" | null };
export type Project = { project_id: string; name: string; created_at: string };

export type Settings = {
  configured: boolean;
  python_enabled?: boolean;
  model?: string;
  detail?: string;
  editable?: Record<string, string | number | null>;
  fields?: Record<string, { value: string | boolean | number | null; source: string }>;
};
export type DataLocation = {
  path: string; default: string; source: string; bytes: number | null; can_move: boolean;
  restart_required: boolean; target: string | null;
  old_copy: { path: string; bytes: number } | null;
};

export type Question = {
  id: string;
  kind?: "single" | "multi" | "text";
  question: string;
  impact: string;
  options: { id: string; label: string }[];
};

export type Card = { card_id: string; available: boolean; questions: Question[]; detail?: string };
export type CardReply = { id: string; text: string } | { id: string; option_id: string } |
  { id: string; option_ids: string[]; text?: string };
export type RequestState = {
  request_id: string;
  attempt_id: string;
  state: string;
  stop_reason: string | null;
  answer_id: string | null;
};
export type RunInput = {
  input_id: string; text: string; state: "pending" | "applied" | "follow_up" | "retrieved"; call_id: string | null;
};
export type Turn = RequestState & {
  question: string; asked_at: string; stage: string; card: Card | null;
  queue_position: number | null; queue_editable: boolean; inputs: RunInput[]; answer_revision: number;
};
export type Event = {
  seq: number; attempt_id: string; kind: string; payload: { stage?: string }; created_at: string;
};

export type Page = { columns: string[]; rows: unknown[][]; row_count: number; note?: string; next_offset?: number | null };
export type Description = {
  revision: number; grain: string; columns: Record<string, { meaning?: string; unit?: string }>;
};
export type Source = {
  ref: string; source_id?: string; name: string; filename: string; version: number; row_count: number;
  worksheet?: string; format?: string; readable: boolean; columns: string[];
  overview?: { blanks: { column: string; count: number }[]; check_layout?: boolean; missing_formula_caches?: number };
};
export type SourceDetail = Source & Page & {
  description?: Description;
  table_info?: { missing_formula_caches?: number; layout?: {
    possible_month_sheet?: string; incomplete_header?: number[]; possible_header_rows?: number[];
    sum_matches?: [number, number][]; single_cell_rows?: number[];
    possible_total_rows?: number[]; possible_notes?: number[]; merged_ranges?: string[]; merges_unchecked?: boolean;
    missing_formula_cells?: string[]; filled_cells?: string[];
  } };
  dtypes?: { name: string; dtype: string; non_null?: number }[];
};
export type ImportTicket = Source | {
  status: "needs_sheet"; ticket_id: string; filename: string; worksheets: string[];
};
export type PersonalFile = {
  file_id: string;
  versions: { file_version_id: string; filename: string; version: number; status: string; worksheets: string[] }[];
};

export type Product = {
  ref: string;
  kind: string;
  status: string;
  reason?: string;
  execution_id?: string;
  execution_method?: string;
  execution_inputs?: string[];
  meta: {
    role?: "coefficients" | "sample_sizes";
    title?: string; label?: string; value?: unknown; unit?: string; scope?: string; summary_text?: string;
    row_count?: number; column_units?: Record<string, string>; data_ref?: string; chart?: { y: string; unit?: string; illustration?: "mechanism" | "example"; origin?: string; purpose?: string };
    metric_basis?: {
      grain?: string;
      source?: string;
      input_rows?: number;
      measures?: { name: string; op: string; left?: string; right?: string; column?: string; denominator?: string; other?: string;
        divisor?: number; ratio_scope?: string; value?: unknown }[];
      calculations?: Record<string, { valid: number; missing: number; excluded: number;
        value_scope?: string; value?: number | null; numerator_valid?: number; denominator_valid?: number;
        paired_numerator_sum?: number | null; paired_denominator_sum?: number | null;
        known_ratio?: number | null; denominator_sum?: number | null;
        full_denominator_sum?: number | null; numerator_sum?: number | null }>;
      input_units?: Record<string, string>;
    };
    conversion?: { input: string; input_rows: number; columns: { column: string; target_type: string;
      original_missing: number; failed: number; converted: number; new_missing: number }[] };
    calculations?: { label: string; formula: string; unit?: string; coverage?: number[];
      periods?: { start: string; end: string; valid: number; rows: number; denominator_valid: number | null }[] }[];
  };
  files: { format: string; status: string; reason?: string; filename?: string }[];
};
export type AnswerNoteCode = string | { code: "result_file_unavailable"; label: string };
/** A hypothesis (H…) or a proposed action (A…) the author filed with an answer; it hangs on the block that states it. */
export type Investigation = {
  id: string; revision: number; status?: string;
  type?: string; claim?: string; metric?: string; scope?: string; test?: string; signal?: string;
  needs?: string; limit?: string; gap?: string; prior?: string;
  target?: string; window?: string; action?: string; basis?: string; verify?: string; stop?: string; when?: string[];
  links: { role: string; ref: string; method: string; execution?: string; sources?: string[]; parents?: string[]; facts?: Record<string, string> }[];
};
/** The same record read now: which of its results are still readable, and the status that follows from it. */
export type InvestigationReading = Investigation & { key: string; current_status: string; stale_refs: string[] };
export type TableDisplay = { labels?: string[]; columns: string[]; rows: number; caption: string; cite: string; prose: string };
export type Answer = {
  answer_id: string; body: string; status: string; delivery: string; redacted: boolean;
  body_code?: string;
  review: { state: string };
  blocks: { id: string; refs: string[]; text: string; table_display?: TableDisplay; investigation?: Investigation }[];
  investigations?: InvestigationReading[];
  notes: string[];
  note_codes?: Record<number, AnswerNoteCode>;
  items: { id: string; kind: string; label: string; state: string; ref?: string; block?: string; missing?: string; reason?: string }[];
  product_views: Product[];
  citations: Record<string, string>;
  sources: { ref: string; status?: string; description_revision: number; description: Description | null }[];
};
export type AnswerUsage = {
  status: string; dispatches?: number;
  calls: { call_id: string; purpose: string }[];
  tokens: Record<string, { known_sum: number; reported_calls: number; unknown_calls: number }>;
};

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, readonly reason: string, detail: string,
    readonly messageArgs: Record<string, string | number> = {}) {
    super(detail || code);
  }
}

export function errorText(error: unknown, t: (zh: string, en: string) => string): string {
  if (error instanceof ApiError) {
    const args = error.messageArgs;
    const jsonLocation = args.line ? `${args.format} line ${args.line}` : args.format;
    switch (error.reason || error.code) {
      case "sqlite_file_header": return t(error.message, "Upload a valid SQLite 3 database file.");
      case "sqlite_wal_backup_required": return t(error.message,
        "The WAL-mode file alone may omit changes. Use SQLite Backup to create a standalone copy, then upload that copy.");
      case "import_filename": return t(error.message, "Choose a file with a name.");
      case "import_format": return t(error.message,
        `Use CSV, TSV, TXT, Excel .xlsx, JSON, JSONL, or SQLite. Received ${args.suffix || "a file with no extension"}.`);
      case "import_text_settings": return t(error.message, "Encoding and delimiter settings apply to CSV, TSV, and TXT files.");
      case "import_encoding": return t(error.message, "Choose UTF-8 or GB18030.");
      case "import_bom": return t("文件含 UTF-8 BOM，请选择 UTF-8 后重试。", "This file has a UTF-8 BOM. Select UTF-8 and try again.");
      case "import_decode": return t(error.message, `The file could not be decoded as ${args.encoding}. Check its encoding and try again.`);
      case "import_legacy_encoding": return t(error.message, "The file is neither UTF-8 nor GB18030 text.");
      case "import_delimiter": return t(error.message, "Choose a comma, tab, or semicolon delimiter.");
      case "import_delimiter_ambiguous": {
        const labels = { comma: t("逗号", "Comma"), tab: t("制表符", "Tab"), semicolon: t("分号", "Semicolon") };
        const current = labels[args.delimiter as keyof typeof labels];
        const alternate = labels[args.alternate as keyof typeof labels];
        return t(`按扩展名使用${current}读出 ${args.width} 列，使用${alternate}可读出 ${args.alternate_width} 列，请明确选择分隔符。`,
          `The column count is ${args.width} with the file extension's default (${current}) and ${args.alternate_width} with ${alternate}. Choose the delimiter explicitly.`);
      }
      case "import_pipe_layout": return t(error.message,
        "This file appears to use pipes. Save it with commas, tabs, or semicolons and try again.");
      case "import_delimiter_legacy": return t(error.message,
        "The file extension's default delimiter gave one column. Check the file's delimiter and try again.");
      case "import_delimited_parse": return t(error.message,
        `Could not parse the ${args.format} table with the selected delimiter (${args.diagnostic}).`);
      case "import_table_parse": return t(error.message, `Could not read the file as a table (${args.diagnostic}).`);
      case "import_no_columns": return t(error.message, "The file contains no recognizable columns.");
      case "import_row_width": return t(error.message,
        `Line ${args.line} has ${args.width} columns. The header has ${args.header_width}.`);
      case "import_row_parse": return t(error.message, `Line ${args.line} does not match the header (${args.diagnostic}).`);
      case "import_row_alignment": return t(error.message, "Data rows do not match the header.");
      case "import_excel_engine": return t(error.message, "The openpyxl Excel reader is unavailable.");
      case "import_excel_parse": return t(error.message, `Could not read the Excel workbook (${args.diagnostic}).`);
      case "import_excel_no_sheets": return t(error.message, "The workbook has no sheet with a header in its first row.");
      case "import_choose_sheet": return t(error.message, "Choose a worksheet.");
      case "import_excel_sheet_missing": return t(error.message, `Worksheet not found: ${args.sheet}`);
      case "import_excel_sheet_header": return t(error.message, `The first row has no recognizable header: ${args.sheet}`);
      case "import_json_utf8": return t(error.message, `${jsonLocation} is not valid UTF-8.`);
      case "import_json_syntax": return t(error.message, `${jsonLocation}, column ${args.column}: ${args.diagnostic}`);
      case "import_json_unicode": return t(error.message, `${jsonLocation} contains invalid Unicode.`);
      case "import_json_depth": return t(error.message, `${jsonLocation} is nested too deeply to read.`);
      case "import_json_duplicate_key": return t(error.message, `${jsonLocation} repeats the key ${args.key}.`);
      case "import_json_number": return t(error.message, `${jsonLocation} contains an out-of-range or non-finite number: ${args.value}`);
      case "import_json_value": return t(error.message, `${jsonLocation}: ${args.diagnostic}`);
      case "import_json_record": return t(error.message, `JSON record ${args.index} must be an object.`);
      case "import_jsonl_record": return t(error.message, `JSONL line ${args.line} must be an object.`);
      case "import_json_exported_table": return t(error.message, "The exported JSON columns and rows do not match.");
      case "import_json_column": return t(error.message, `JSON column ${args.column} must be an array.`);
      case "import_json_column_length": return t(error.message,
        `JSON column ${args.column} has ${args.rows} rows. All columns must have ${args.expected} rows.`);
      case "import_json_shape": return t(error.message, "Use an array of JSON objects, or an object with equal-length arrays as columns.");
      case "import_sheet_choice": return t(error.message, "Choose a worksheet from this workbook's list.");
      case "import_sheet_selected": return t(error.message, "This import already selected a different worksheet. Start a new import to change it.");
      case "import_command_conflict": return t(error.message, "This import was registered with different settings or content. Start a new import.");
      case "import_ticket_missing": return t(error.message, "This import is unavailable. Start a new import.");
      case "import_target_missing": return t(error.message, "The source to replace is unavailable in this session.");
      case "import_target_changed": return t(error.message, "The source changed. Reopen its current version before replacing it.");
      case "sqlite_parameters_shape": return t("绑定参数须为数组或对象", "Bound parameters must be an array or object.");
      case "sqlite_parameter_value": return t("参数支持 null、文本、有符号 64 位整数和有限实数",
        "Bound values must be null, text, signed 64-bit integers, or finite real numbers.");
      case "sqlite_statement": return t("查询须为单条 SELECT 或 WITH，长度上限 65536 字符",
        "Enter one SELECT or WITH statement of at most 65,536 characters.");
      case "sqlite_parameters_size": return t("绑定参数超过 65536 字节", "Bound parameters exceed 65,536 bytes.");
      case "sqlite_row_limit": return t("查询结果超过行数上限，请缩小读取范围",
        "The query returned too many rows. Narrow the query and try again.");
      case "sqlite_byte_limit": return t("查询结果超过字节上限，请缩小读取范围",
        "The query result exceeds the size limit. Narrow the query and try again.");
      case "sqlite_query_stopped": return t("查询已停止或超时", "The query was stopped or timed out.");
      case "sqlite_database_unreadable": return t("SQLite 原件损坏或不可读", "The SQLite file is damaged or unreadable.");
      case "sqlite_read_only_unavailable": return t("SQLite 只读设置未生效", "SQLite read-only mode could not be enabled.");
      case "sqlite_application_database": return t("应用实例数据库不能作为查询来源",
        "The application's own database cannot be queried as a data source.");
      case "sqlite_query_unicode": return t("查询和绑定参数须为有效 Unicode", "The query and bound parameters must be valid Unicode.");
      case "sqlite_snapshot_name": return t("快照名称须为 1—128 个字符，且不含路径或引用分隔符",
        "Use a snapshot name of 1 to 128 characters without path or reference separators.");
      case "snapshot_changed": return t("快照目标已存在或换版，请核对当前版本", "The snapshot already exists or its version changed. Check the current version.");
      case "snapshot_name_taken": return t("该名称属于其他来源，请另选快照名称", "Another source uses this name. Choose a different snapshot name.");
      case "description_changed": return t("说明已被并发修改，请核对最新版本", "The description changed. Check the latest revision.");
      case "project_changed": return t("会话归属已更新，请核对当前项目", "The session moved. Check its current project.");
      case "source_version_changed": return t("来源已换版，请确认使用哪个版本", "The source version changed. Confirm which version to use.");
      case "attempt_not_awaiting": return t("该轮已不再等待确认", "This request is no longer awaiting confirmation.");
      case "binding_removed": return t("该来源已从原会话移除", "Source removed from the original chat.");
      case "source_deleted": return t("源文件已删除", "Source file deleted.");
      case "revoked": return t("读取权限已撤销", "Read access was revoked.");
      case "other_session": return t("当前会话无权读取此内容", "This content is outside the current session.");
      case "session_unavailable": return t("会话不可用", "Session unavailable");
      case "commit_unconfirmed": return t("刚才未能查到运行状态，请先核对原会话。", "The status check was unavailable. Check the original chat before sending again.");
      case "answer_unavailable": return t("答复不可用", "Answer unavailable");
      case "data_root_moved": return t("数据位置已迁移，请从新位置重启", "The data location moved. Restart from the new location.");
    }
  }
  return error instanceof Error ? error.message : t("操作失败", "The operation failed");
}

const accessKey = "kratos.access";
let entryExchange: Promise<void> | undefined;

async function checked(response: Response) {
  if (response.ok) return response;
  const error = await response.json().catch(() => ({}));
  throw new ApiError(response.status, error.error ?? "http_error", error.reason ?? "",
    error.detail ?? error.message ?? "", error.message_args);
}

async function send(path: string, options: RequestInit = {}, authorized = true) {
  const headers = new Headers(options.headers);
  const access = authorized ? sessionStorage.getItem(accessKey) : null;
  if (access) headers.set("X-Kratos-Access", access);
  try {
    return await checked(await fetch(path, { ...options, headers, cache: "no-store", redirect: "error" }));
  } catch (error) {
    if (authorized && error instanceof ApiError && error.code === "access_denied" &&
        sessionStorage.getItem(accessKey) === access) sessionStorage.removeItem(accessKey);
    throw error;
  }
}

function post(body?: unknown): RequestInit {
  return body === undefined ? { method: "POST" } :
    jsonPost(JSON.stringify(body));
}

function jsonPost(body: string): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body };
}

function readObject(text: string): unknown {
  // Keep complete JSON strings intact, including escapes. Only exact integer tokens outside them
  // need a text projection before the browser converts JSON numbers to doubles.
  const stringsAndNumbers = /"(?:[^"\\]|\\.)*"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  return JSON.parse(text.replace(stringsAndNumbers, token =>
    token.startsWith('"') || /[.eE]/.test(token) || Number.isSafeInteger(Number(token))
      ? token : JSON.stringify(token)));
}

type Shape = "array" | "boolean" | "string" | "object" | "number";
type Fields = Record<string, Shape>;
function shape<T>(value: unknown, fields: Fields): T {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid API response");
  for (const [key, type] of Object.entries(fields)) {
    const field = (value as Record<string, unknown>)[key];
    if (type === "array" ? !Array.isArray(field) : typeof field !== type) throw new Error("Invalid API response");
  }
  return value as T;
}

async function object<T>(path: string, fields: Fields, options?: RequestInit) {
  return shape<T>(readObject(await (await send(path, options)).text()), fields);
}

async function list<T>(path: string, fields: Fields) {
  const rows: unknown = await (await send(path)).json();
  if (!Array.isArray(rows)) throw new Error("Invalid API response");
  return rows.map(row => shape<T>(row, fields));
}

export function enter(): Promise<void> {
  const entry = new URLSearchParams(location.hash.slice(1)).get("entry");
  if (!entry) return entryExchange ?? Promise.resolve();
  history.replaceState(null, "", location.pathname + location.search);
  sessionStorage.removeItem(accessKey);
  entryExchange = send("/api/access/exchange", post({ entry }), false).then(async response => {
    const grant = shape<{ access: string }>(await response.json(), { access: "string" });
    sessionStorage.setItem(accessKey, grant.access);
  }).finally(() => { entryExchange = undefined; });
  return entryExchange;
}

const enc = encodeURIComponent;
const session = (id: string) => `/api/sessions/${enc(id)}`;
const run = (id: string, attempt: string) => `${session(id)}/runs/${enc(attempt)}`;
const source = (id: string, ref: string) => `${session(id)}/sources/${enc(ref)}`;
const result = (id: string, ref: string) => `${session(id)}/results/${enc(ref)}`;
const page: Fields = { columns: "array", rows: "array", row_count: "number" };
const request: Fields = { request_id: "string", attempt_id: "string", state: "string" };

export type ReportContent = Pick<Answer, "answer_id" | "delivery" | "redacted" | "blocks" | "citations" |
  "notes" | "items" | "product_views" | "sources"> & {
  has_files: boolean; question?: string;
  versions: { source_id: string; name: string; version: number; worksheet?: string; file_version_id: string; status?: string }[];
};
export type ReportPreview = { content: ReportContent; revision?: string; question?: string; reason?: string };
export type ReportSummary = { report_id: string; answer_id: string; title: string; created_at: string; state: string;
  origin: string; session_id: string; delivery: string };
export type Report = ReportSummary & { content: ReportContent };
const report = (id: string) => "/api/reports/" + enc(id);
const reportFields: Fields = { report_id: "string", answer_id: "string", title: "string", created_at: "string" };

export async function saveDownload(response: Response, fallback: string) {
  const file = response.headers.get("Content-Disposition")?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = file ? decodeURIComponent(file) : fallback;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const api = {
  reportExport: (id: string, format: string) => send(`${report(id)}/exports/${enc(format)}`),
  reportSource: (id: string, sourceId: string) => object<Page>(`${report(id)}/sources/${enc(sourceId)}`, page),
  reportPreview: (id: string, answer: string) => object<ReportPreview>(
    `${session(id)}/answers/${enc(answer)}/report-preview`, { content: "object" }),
  saveReport: (data: { session_id: string; answer_id: string; revision: string; command_id: string;
    title: string; include_question: boolean }) =>
    object<Pick<ReportSummary, "report_id" | "title">>("/api/reports", reportFields, post(data)),
  reports: (query: string) => list<ReportSummary>("/api/reports?q=" + enc(query), reportFields),
  report: (id: string) => object<Report>(report(id), { ...reportFields, content: "object" }),
  reportTable: (id: string, ref: string, offset: number) =>
    object<Page>(`${report(id)}/tables/${enc(ref)}?offset=${offset}`, page),
  reportChart: (id: string, ref: string) => send(`${report(id)}/charts/${enc(ref)}`),
  renameReport: (id: string, title: string) => send(report(id) + "/rename", post({ title })),
  deleteReport: (id: string) => send(report(id) + "/delete", post()),
  settings: () => object<Settings>("/api/settings", { configured: "boolean" }),
  dataLocation: () => object<DataLocation>("/api/data-location", {
    path: "string", source: "string", default: "string", can_move: "boolean", restart_required: "boolean",
  }),
  moveData: (path: string, command_id: string) =>
    object<{ restart_required: boolean; target: string }>("/api/data-location", {
      restart_required: "boolean", target: "string",
    }, post({ path, command_id })),
  cleanupData: (path: string) => send("/api/data-location/cleanup", post({ path })),
  saveSettings: (draft: Record<string, string>) =>
    object<{ settings: Settings }>("/api/settings/test-and-save", { settings: "object" }, post(draft)),
  setPythonEnabled: (python_enabled: boolean) => object<Settings>(
    "/api/settings/execution", { configured: "boolean", python_enabled: "boolean" }, post({ python_enabled })),
  sessions: () => list<Session>("/api/sessions", { session_id: "string", created_at: "string" }),
  newSession: (project_id?: string, command_id?: string) =>
    object<{ session_id: string }>("/api/sessions", { session_id: "string" }, post({ project_id, command_id })),
  forkSession: (id: string, command_id: string, answer_id: string, include_answer: boolean) =>
    object<{ session_id: string }>(`${session(id)}/branches`, { session_id: "string" }, post({ command_id, answer_id, include_answer })),
  deleteAnswer: (id: string, answer: string) => send(`${session(id)}/answers/${enc(answer)}/delete`, post()),
  renameSession: (id: string, title: string) =>
    object<{ title: string }>(session(id) + "/rename", { title: "string" }, post({ title })),
  deleteSession: (id: string) => send(`${session(id)}/delete`, post()),
  projects: () => list<Project>("/api/projects", { project_id: "string", name: "string", created_at: "string" }),
  createProject: (command_id: string, name: string) =>
    object<Project>("/api/projects", { project_id: "string", name: "string", created_at: "string" }, post({ command_id, name })),
  removeProject: (id: string, command_id: string) => send(`/api/projects/${enc(id)}/remove`, post({ command_id })),
  assignProject: (id: string, command_id: string, project_id: string | null, expected_project_id: string | null) =>
    send(`${session(id)}/project`, post({ command_id, project_id, expected_project_id })),
  turns: (id: string) => list<Turn>(`${session(id)}/turns`, { ...request, question: "string", stage: "string", inputs: "array" }),
  events: (id: string, after: number) =>
    list<Event>(`${session(id)}/events?after=${after}`, { seq: "number", kind: "string", attempt_id: "string" }),
  answer: (id: string, answerId: string) => object<Answer>(`${session(id)}/answers/${enc(answerId)}`, {
    answer_id: "string", body: "string", delivery: "string", review: "object", redacted: "boolean",
    blocks: "array", product_views: "array", items: "array", notes: "array", sources: "array", citations: "object",
  }),
  request: (requestId: string) => object<RequestState>(`/api/requests/${enc(requestId)}`, request),
  ask: (id: string, request_id: string, question: string) =>
    object<RequestState>(`${session(id)}/requests`, request, post({ request_id, question })),
  confirm: (id: string, card: string, answers: CardReply[], adopt_current: boolean) =>
    send(`${session(id)}/cards/${enc(card)}/answer`, post({ answers, adopt_current })),
  stop: (id: string, attempt: string) => send(`${run(id, attempt)}/cancel`, post()),
  supplement: (id: string, attempt: string, input_id: string, text: string) =>
    object<RunInput>(`${run(id, attempt)}/inputs`, { input_id: "string", text: "string", state: "string" },
      post({ input_id, text })),
  takeInput: (id: string, attempt: string, input: string) =>
    object<RunInput>(`${run(id, attempt)}/inputs/${enc(input)}/retrieve`, { input_id: "string", text: "string", state: "string" }, post()),
  editQueued: (id: string, attempt: string, expected_question: string, question: string) =>
    send(`${run(id, attempt)}/edit`, post({ expected_question, question })),
  reorder: (id: string, attempt: string, command_id: string, expected: string[], position: number) =>
    send(`${run(id, attempt)}/reorder`, post({ command_id, expected, position })),
  prioritize: (id: string, attempt: string, command_id: string) =>
    send(`${run(id, attempt)}/priority`, post({ command_id })),
  sources: (id: string) => list<Source>(`${session(id)}/sources`, {
    ref: "string", name: "string", version: "number", readable: "boolean",
  }),
  source: (id: string, ref: string, limit: number) =>
    object<SourceDetail>(`${source(id, ref)}?limit=${limit}`, { ...page, ref: "string", version: "number" }),
  querySQLite: (id: string, ref: string, { parameters, ...query }: {
    command_id: string; name: string; sql: string; parameters: string; expected_version?: number;
  }) => {
    // Validate the JSON separately and send its tokens unchanged so SQLite binds integers as integers.
    JSON.parse(parameters);
    const body = `${JSON.stringify(query).slice(0, -1)},"parameters":${parameters}}`;
    return object<SourceDetail>(`${source(id, ref)}/query`, { ...page, ref: "string", version: "number" }, jsonPost(body));
  },
  introduce: (id: string, command_id: string, file_id: string, file_version_id: string, worksheet: string | null) =>
    object<Source>(`${session(id)}/source-bindings`, { ref: "string", readable: "boolean", source_id: "string" },
      post({ command_id, file_id, file_version_id, worksheet })),
  removeBinding: (id: string, sourceId: string, command_id: string) =>
    send(`${session(id)}/source-bindings/${enc(sourceId)}/remove`, post({ command_id })),
  deleteVersion: (file: string, version: string, command_id: string) =>
    send(`/api/personal-files/${enc(file)}/versions/${enc(version)}/delete`, post({ command_id })),
  revokeVersion: (file: string, version: string, command_id: string) =>
    send(`/api/personal-files/${enc(file)}/versions/${enc(version)}/revoke`, post({ command_id })),
  description: (id: string, ref: string, body: Omit<Description, "revision"> & { expected_revision: number }) =>
    send(`${source(id, ref)}/description`, post(body)),
  async upload(id: string, file: File, options: URLSearchParams, replace?: Source) {
    options.set("filename", file.name);
    options.set("command_id", crypto.randomUUID());
    if (replace) options.set("expected_version", String(replace.version));
    const path = replace ? `${source(id, replace.name)}/replace` : `${session(id)}/sources`;
    const data = await (await send(`${path}?${options}`, { method: "POST", body: file })).json();
    return data.status === "needs_sheet"
      ? shape<ImportTicket>(data, { ticket_id: "string", worksheets: "array" })
      : shape<ImportTicket>(data, { ref: "string" });
  },
  selectSheet: (id: string, ticket: string, worksheet: string) =>
    object<Source>(`${session(id)}/source-imports/${enc(ticket)}/select`, { ref: "string" }, post({ worksheet })),
  personal: () => list<PersonalFile>("/api/personal-files", { file_id: "string", versions: "array" }),
  async personalPreview(file: string, version: string, worksheet: string, limit: number) {
    const params = new URLSearchParams({ limit: String(limit) });
    if (worksheet) params.set("worksheet", worksheet);
    const data = await object<Omit<Page, "columns"> & { columns: { name: string }[] }>(
      `/api/personal-files/${enc(file)}/versions/${enc(version)}/preview?${params}`, page);
    return { ...data, columns: data.columns.map(column => column.name) };
  },
  result: (id: string, ref: string, offset: number) => object<Page>(`${result(id, ref)}?after=${offset}&limit=50`, page),
  file: (id: string, answerId: string, ref: string, format: string, inline = false) =>
    send(`${result(id, ref)}/files/${enc(format)}?answer_id=${enc(answerId)}${inline ? "&inline=1" : ""}`),
  reproduce: (id: string, answerId: string, ref?: string) =>
    send(`${session(id)}/answers/${enc(answerId)}/reproduction?files=1${ref ? `&ref=${enc(ref)}` : ""}`),
  answerUsage: (id: string, answerId: string) =>
    object<AnswerUsage>(`${session(id)}/answers/${enc(answerId)}/usage`, { status: "string", calls: "array", tokens: "object" }),
};
