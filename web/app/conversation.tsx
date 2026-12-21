"use client";

import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, errorText, type Answer, type Card, type CardReply, type Event, type Source, type Turn } from "./api";
import { useDragSort } from "./sort";
import { FormalAnswer } from "./answer";
import { Icon, IconButton, type Translate } from "./kit";

type Conversation = {
  session: string;
  turns: Turn[];
  events: Event[];
  sources: Source[];
  answers: Map<string, Answer>;
};

export function useConversation(session: string, connected: boolean, version: number, onFailure: (error: unknown) => void) {
  const [data, setData] = useState<Conversation>();
  const [unconfirmed, setUnconfirmed] = useState("");
  const cache = useRef({ session: "", entries: new Map<string, { revision: number; answer: Answer | null }>() });
  const updateAnswer = useCallback((id: string, answer: Answer) => {
    if (cache.current.session !== id) return;
    const entry = cache.current.entries.get(answer.answer_id);
    if (!entry) return;
    entry.answer = answer;
    setData(current => current?.session === id ?
      { ...current, answers: new Map(current.answers).set(answer.answer_id, answer) } : current);
  }, []);
  useEffect(() => {
    if (!connected) {
      cache.current.entries.clear();
      setData(current => current?.answers.size ? { ...current, answers: new Map() } : current);
      return;
    }
    if (!session) return;
    if (cache.current.session !== session) cache.current = { session, entries: new Map() };
    const { entries } = cache.current;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let cursor = 0;
    let facts: Event[] = [];
    let previous = "";

    async function poll() {
      try {
        const [turns, events, sources] = await Promise.all([api.turns(session), api.events(session, cursor), api.sources(session)]);
        if (!active) return;
        const identity = JSON.stringify([turns, sources]);
        const revisions = new Map(turns.flatMap(turn =>
          turn.answer_id ? [[turn.answer_id, turn.answer_revision] as const] : []));
        let invalidated = false;
        for (const [id, entry] of entries) {
          if (revisions.get(id) === entry.revision) continue;
          entries.delete(id);
          invalidated = true;
        }
        const view = () => ({ session, turns, sources, events: facts, answers: new Map(
          [...entries].flatMap(([id, entry]) => entry.answer ? [[id, entry.answer] as const] : []),
        ) });
        if (invalidated) setData(view());
        if (events.length) {
          facts = facts.concat(events);
          cursor = events[events.length - 1].seq;
        }
        const missing = [...revisions].filter(([id]) => !entries.has(id));
        const loaded = await Promise.all(missing.map(async ([id, revision]) => {
          try { return [id, { revision, answer: await api.answer(session, id) }] as const; }
          catch (error) {
            if (error instanceof ApiError && (error.status === 404 || error.code === "Denied"))
              return [id, { revision, answer: null }] as const;
            throw error;
          }
        }));
        if (!active) return;
        setUnconfirmed("");
        for (const [id, entry] of loaded) entries.set(id, entry);
        if (identity !== previous || loaded.length || events.length) setData(view());
        previous = identity;
        for (const [id, { answer }] of loaded) {
          if (answer) {
            const mark = `startzero:${id}:formal-read`;
            if (!performance.getEntriesByName(mark).length) performance.mark(mark);
          }
        }
      } catch (error) {
        if (!active) return;
        if (error instanceof ApiError && (error.code === "access_denied" || error.reason === "data_root_moved"
          || error.status === 404)) {
          entries.clear();
          setData(undefined);
          onFailure(error);
          return;
        }
        if (error instanceof ApiError && error.reason === "commit_unconfirmed") setUnconfirmed(session);
        else onFailure(error);
      }
      if (active) timer = setTimeout(poll, 700);
    }

    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [session, connected, version, onFailure]);
  return { data: data?.session === session ? data : undefined, updateAnswer,
    statusPending: connected && !!session && unconfirmed === session };
}

const clock = (seconds: number) => {
  const total = Number.isFinite(seconds) ? Math.max(0, Math.round(seconds)) : 0;
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
};

// The time of day an answer landed, shown at the end of its action row.
const timeOfDay = (iso: string) => {
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? new Date(parsed).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : undefined;
};

const inputLabel = (state: string, t: Translate) => state === "applied" ? t("已补充到本轮 · 已生效", "Added to this round · applied") :
  state === "follow_up" ? t("待处理的后续输入", "Follow-up input") :
  t("已补充到本轮 · 将在下一次分析前生效", "Added to this round · applies before the next analysis");

function Confirmation({ session, attempt, card, refresh, t }: {
  session: string; attempt: string; card: Card; refresh: () => void; t: Translate;
}) {
  const [index, setIndex] = useState(0);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [multiChoices, setMultiChoices] = useState<Record<string, string[]>>({});
  const [text, setText] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [adopt, setAdopt] = useState(false);
  async function cancel() {
    setBusy(true);
    setError("");
    try { await api.stop(session, attempt); refresh(); }
    catch (error) { setError(errorText(error, t)); }
    finally { setBusy(false); }
  }
  const cancelButton = <button type="button" className="sk-btn sk-btn--ghost" disabled={busy}
    onClick={() => void cancel()}>{t("取消待答", "Cancel confirmation")}</button>;
  if (!card.available) return <aside className="sk-ask">
    <div className="sk-ask__invalid"><Icon name="ban" /><span>{t("这张确认卡当前不可读", "This confirmation is no longer available")}</span></div>
    {error && <p role="alert" className="sk-ask__err">{error}</p>}
    <div className="sk-ask__foot" style={{ marginTop: 10 }}>{cancelButton}</div>
  </aside>;
  const question = card.questions[index];
  if (!question) return null;
  const count = card.questions.length;
  const complete = Boolean(text[question.id]?.trim() || choices[question.id] || multiChoices[question.id]?.length);
  async function submit(useCurrent = false) {
    if (!complete || busy) return;
    setError("");
    if (!useCurrent && index + 1 < count) { setIndex(index + 1); return; }
    const answers: CardReply[] = [];
    for (const q of card.questions) {
      if (q.kind === "multi" && (text[q.id]?.trim() || multiChoices[q.id]?.length)) {
        answers.push({ id: q.id, option_ids: multiChoices[q.id] || [], ...(text[q.id]?.trim() ? { text: text[q.id] } : {}) });
      }
      else if (text[q.id]?.trim()) answers.push({ id: q.id, text: text[q.id] });
      else if (choices[q.id]) answers.push({ id: q.id, option_id: choices[q.id] });
      else { setIndex(card.questions.indexOf(q)); return; }
    }
    setBusy(true);
    try {
      await api.confirm(session, card.card_id, answers, useCurrent);
      refresh();
    } catch (error) {
      setError(errorText(error, t));
      setAdopt(error instanceof ApiError && error.reason === "source_version_changed");
    } finally { setBusy(false); }
  }
  const own = question.kind === "multi" ? t("补充说明（可选）", "Additional note (optional)") : t("用自己的话回答", "Answer in your own words");
  return <section className="sk-ask" aria-label={t("提问卡", "Confirmation card")}>
    <div className="sk-ask__head"><Icon name="help" />{t("需要你确认", "Your input is needed")}
      {count > 1 && <span className="sk-ask__step">
        <span className="sk-ask__dots" aria-hidden="true">
          {card.questions.map((item, dot) => <i key={item.id} className={dot < index ? "is-done" : dot === index ? "is-on" : ""} />)}
        </span>{index + 1} / {count}</span>}
    </div>
    <h3 className="sk-ask__q">{question.question}</h3>
    {question.impact && <p className="sk-ask__why">{question.impact}</p>}
    <fieldset className="sz-plain-fieldset" key={question.id}>
      {question.options.map(option => {
        const checked = question.kind === "multi" ? Boolean(multiChoices[question.id]?.includes(option.id)) :
          choices[question.id] === option.id;
        return <label className={`sk-opt${checked ? " is-checked" : ""}`} key={option.id}>
          <input type={question.kind === "multi" ? "checkbox" : "radio"} className="sk-opt__in"
            name={`${card.card_id}-${question.id}`} value={option.id} checked={checked} onChange={() => {
              if (question.kind === "multi") {
                const prior = multiChoices[question.id] || [];
                setMultiChoices({ ...multiChoices, [question.id]: checked ? prior.filter(id => id !== option.id) : [...prior, option.id] });
                return;
              }
              setChoices({ ...choices, [question.id]: option.id });
              setText({ ...text, [question.id]: "" });
            }} />
          <span className={question.kind === "multi" ? "sk-check" : "sk-radio"} aria-hidden="true">
            {question.kind === "multi" && <Icon name="check" />}</span>
          <span className="sk-opt__body">{option.label}</span>
        </label>;
      })}
      <div className="sk-ask__extra">
        <label htmlFor={`${card.card_id}-${question.id}-text`}>{own}</label>
        <textarea id={`${card.card_id}-${question.id}-text`} rows={3} className="sk-input" aria-label={own}
          value={text[question.id] || ""} onChange={event => {
            setText({ ...text, [question.id]: event.target.value });
            setChoices({ ...choices, [question.id]: "" });
          }} />
      </div>
    </fieldset>
    {error && <div className="sk-ask__err" role="alert"><Icon name="alert" />{error}</div>}
    <div className="sk-ask__foot">
      {cancelButton}<span className="sk-spacer" />
      {index > 0 && <button type="button" className="sk-btn sk-btn--ghost" onClick={() => setIndex(index - 1)}>{t("上一题", "Back")}</button>}
      <button type="button" className="sk-btn sk-btn--primary" disabled={busy || !complete} onClick={() => void submit()}>
        {index + 1 < count ? t("下一题", "Next") : t("提交答复", "Submit confirmation")}</button>
      {adopt && <button type="button" className="sk-btn sk-btn--secondary" disabled={busy} onClick={() => void submit(true)}>
        {t("按当前来源版本继续", "Continue with current source versions")}</button>}
    </div>
    <p className="sk-hint" style={{ marginTop: 10 }}>{t("需要你确认口径后本轮才会继续；也可以先在下方提别的问题。",
      "This round continues once you confirm. You can also ask something else below first.")}</p>
  </section>;
}

export function isRunning(turn: Turn) {
  return ["queued", "running", "drafted", "committing"].includes(turn.state);
}

/** Why a round stopped or failed, in the words the design uses (`reason.*` in its i18n); codes outside the list are
 *  reported as unknown, with the code itself kept visible. */
export function stopReason(reason: string | null, t: Translate) {
  const labels: Record<string, string> = {
    // The round itself
    cancelled: t("用户取消", "Cancelled by user"),
    budget_exhausted: t("整轮额度或时间用尽", "Round budget or time exhausted"),
    draft_truncated: t("终稿被截断", "Final draft truncated"),
    empty_draft: t("模型没有给出答复正文", "The model returned no answer body"),
    review_unavailable: t("审核未完成", "Review not completed"),
    commit_failed: t("正式保存失败", "Formal save failed"),
    commit_precondition_changed: t("提交期间授权发生变化", "Authorization changed while saving"),
    internal_error: t("应用内部错误", "Internal error"),
    interrupted: t("运行已中断", "Run interrupted"),
    effect_unknown: t("执行效果未知", "Execution effect unknown"),
    // What could be sent
    over_capacity: t("拟发请求超过模型容量上限", "Request exceeds the model capacity limit"),
    capacity_unconfirmed: t("无法确认容量", "Capacity could not be confirmed"),
    history_unavailable: t("历史记录里有未结束的工具调用，无法发送", "The history holds an unfinished tool call and could not be sent"),
    // The model service
    timeout: t("模型服务响应超时", "The model service did not answer in time"),
    network: t("无法连接模型服务", "Could not reach the model service"),
    protocol_error: t("模型服务的返回无法解析", "The model service returned something that could not be parsed"),
    stream_error: t("模型服务返回了错误", "The model service reported an error"),
    auth_rejected: t("模型服务拒绝了 API Key", "The model service rejected the API key"),
    model_unavailable: t("模型不可用", "The model is unavailable"),
    rate_limited: t("请求过于频繁", "Too many requests"),
    upstream_error: t("模型服务出错", "The model service failed"),
    http_error: t("模型服务返回了意外的状态", "The model service returned an unexpected status"),
    // The saved model connection
    not_configured: t("尚未配置模型连接", "No model connection configured"),
    saved_invalid: t("已保存的模型连接不可用", "The saved model connection is unusable"),
    credential_unavailable: t("已保存的 API Key 不可用", "The saved API key is unavailable"),
    missing_key: t("缺少 API Key", "The API key is missing"),
    invalid_base_url: t("服务地址无效", "The service address is invalid"),
    invalid_model: t("模型 ID 无效", "The model ID is invalid"),
    invalid_reasoning: t("该模型不支持所选推理程度", "The model does not support the chosen reasoning effort"),
    invalid_model_limits: t("模型上限设置无效", "The model limit settings are invalid"),
    env_file_unreadable: t("无法读取模型配置文件", "The model configuration file could not be read"),
    env_file_invalid: t("模型配置文件格式无效", "The model configuration file is invalid"),
    project_config_unknown: t("项目配置里有无法识别的字段", "The project configuration has unrecognized fields"),
    project_config_incomplete: t("项目配置不完整", "The project configuration is incomplete"),
    explicit_missing_file: t("指定的配置文件不存在", "The named configuration file does not exist"),
    explicit_incomplete: t("指定的配置文件不完整", "The named configuration file is incomplete"),
    // Resuming after a confirmation
    attempt_not_awaiting: t("该轮已不再等待确认", "The round is no longer awaiting confirmation"),
    revoked: t("读取权限已撤销", "Read access was revoked"),
    source_version_changed: t("来源已换到新版本", "A source moved to a new version"),
  };
  return reason ? labels[reason] || t(`未知原因（${reason}）`, `Unknown reason (${reason})`) : "";
}

export function stageLabel(stage: string, t: Translate) {
  const labels: Record<string, string> = {
    queued: t("已排队", "Queued"), processing: t("正在处理", "Processing"), computing: t("正在计算", "Computing"),
    computed: t("计算完成", "Computed"), execution_failed: t("计算失败", "Computation failed"),
    exporting: t("正在生成文件", "Preparing files"), exported: t("文件已生成", "Files prepared"),
    export_partial: t("部分文件已生成", "Some files prepared"), export_failed: t("文件生成失败", "File generation failed"),
    reviewing: t("正在审核", "Reviewing"), review_failed: t("审核未完成", "Review incomplete"),
    awaiting_confirmation: t("等待确认", "Waiting for confirmation"), committed: t("已提交", "Submitted"),
    stopped: t("已停止", "Stopped"), cancelled: t("已取消", "Cancelled"), failed: t("失败", "Failed"),
    superseded: t("已替换", "Superseded"),
  };
  return labels[stage] || stage;
}

/** The collapsed divider above a finished answer; the step list only shows while it is open. */
function Process({ events, askedAt, open, toggle, t }: {
  events: Event[]; askedAt: string; open: boolean; toggle: () => void; t: Translate;
}) {
  const stages = events.filter(event => event.kind === "progress" && event.payload.stage);
  if (!stages.length) return null;
  const started = Date.parse(askedAt);
  const ended = Date.parse(stages[stages.length - 1].created_at);
  const failed = stages.filter(event => /failed/.test(event.payload.stage || "")).length;
  const stepIcon = { done: "check", wait: "clock", failed: "alert" } as const;
  return <>
    <div className={`sk-process${open ? " is-open" : ""}`}>
      <button type="button" className="sk-process__btn" aria-expanded={open} onClick={toggle}>
        <Icon name="chev-r" />{t(`分析了 ${clock((ended - started) / 1000)}`, `Analyzed for ${clock((ended - started) / 1000)}`)}
        {failed > 0 && <span className="sk-process__flag">{t(`${failed} 个阶段失败`, `${failed} failed`)}</span>}
      </button>
    </div>
    <div className="sk-steps">{stages.map((event, index) => {
      const from = Date.parse(event.created_at);
      const to = index + 1 < stages.length ? Date.parse(stages[index + 1].created_at) : ended;
      const stage = event.payload.stage || "";
      const state = /failed/.test(stage) ? "failed" : stage === "awaiting_confirmation" ? "wait" : "done";
      return <div className={`sk-step sk-step--${state}`} key={event.seq}>
        <Icon name={stepIcon[state]} /><span className="sk-step__name">{stageLabel(stage, t)}</span>
        <span className="sk-step__detail" /><span className="sk-step__time">{clock((to - from) / 1000)}</span>
      </div>;
    })}</div>
  </>;
}

export function ConversationView({ data, t, refresh, failure, onRetrieve, onBranch, onEdit, onCopy, updateAnswer, process, toggleProcess,
  openReports, notes }: {
  data: Conversation; t: Translate; refresh: () => void; failure: (error: unknown) => void;
  onRetrieve: (text: string) => void; onCopy: (text: string) => void;
  onBranch: (session: string, turn: Turn, includeAnswer: boolean) => void;
  onEdit: (session: string, turn: Turn, text: string) => void;
  updateAnswer: (session: string, answer: Answer) => void;
  process: Record<string, boolean>; toggleProcess: (attempt: string) => void;
  openReports: () => void;
  /** Blocks kept between rounds, each after the round named by `after` (none: before the first). */
  notes?: { key: string; after: string; node: ReactNode }[];
}) {
  const [busy, setBusy] = useState("");
  const [editing, setEditing] = useState<{ id: string; text: string }>();
  const [now, setNow] = useState(() => Date.now());
  const live = data.turns.some(turn => isRunning(turn) && turn.state !== "queued");
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [live]);
  async function change(turn: Turn, action: () => Promise<unknown>) {
    setBusy(turn.attempt_id);
    try { await action(); refresh(); }
    catch (error) { failure(error); }
    finally { setBusy(""); }
  }
  const elapsed = (turn: Turn) => (now - Date.parse(turn.asked_at)) / 1000;
  const shown = data.turns.filter(turn => turn.state !== "queued");
  const after = (request: string) => notes?.filter(note => note.after === request);
  // A note whose round is gone stays in view at the end rather than leaving with it.
  const orphaned = notes?.filter(note => note.after && !shown.some(turn => turn.request_id === note.after));
  return <>{after("")?.map(note => <Fragment key={note.key}>{note.node}</Fragment>)}
    {shown.map(turn => {
    const answer = turn.answer_id ? data.answers.get(turn.answer_id) : undefined;
    const events = data.events.filter(event => event.attempt_id === turn.attempt_id);
    const running = isRunning(turn);
    const waiting = turn.state === "awaiting_confirmation" && Boolean(turn.card);
    const ended = !running && !answer && !turn.card;
    const blocked = busy === turn.attempt_id;
    const reason = stopReason(turn.stop_reason, t);
    const stopMeta = [reason, turn.answer_id ? "" : t("本轮没有正式答复", "No formal answer this round")].filter(Boolean).join(" · ");
    const asked = Date.parse(turn.asked_at);
    return <Fragment key={turn.request_id}><div className="sk-turn" id={turn.attempt_id} data-request={turn.request_id}>
      <div className="sk-user">
        {editing?.id === turn.request_id ? <form className="sk-bubble sk-bubble--edit" onSubmit={event => {
          event.preventDefault();
          setEditing(undefined);
          onEdit(data.session, turn, editing.text.trim());
        }}>
          <textarea className="sk-input" rows={3} autoFocus aria-label={t("编辑", "Edit")} value={editing.text}
            onChange={event => setEditing({ id: turn.request_id, text: event.target.value })}
            onKeyDown={event => { if (event.key === "Escape") setEditing(undefined); }} />
          <div className="sk-bubble__acts">
            <span className="sk-hint">{t("保存后会从这一轮新建分支会话，原会话保持不变。",
              "Saving creates a new branch from this turn. The original chat is unchanged.")}</span><span className="sk-spacer" />
            <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => setEditing(undefined)}>{t("取消", "Cancel")}</button>
            <button type="submit" className="sk-btn sk-btn--primary sk-btn--sm" disabled={!editing.text.trim()}>
              {t("保存并新建分支", "Save as new branch")}</button>
          </div>
        </form> : <div className="sk-bubble sz-lines">{turn.question}</div>}
        <div className="sk-actions">
          <IconButton icon="copy" label={t("复制", "Copy")} action={() => onCopy(turn.question)} />
          {answer && !editing && <IconButton icon="pencil" label={t("编辑", "Edit")}
            action={() => setEditing({ id: turn.request_id, text: turn.question })} />}
        </div>
      </div>
      {turn.inputs.filter(input => input.state !== "retrieved").map(input => <div className="sk-user" key={input.input_id}>
        <div className="sk-bubble sz-lines">{input.text}</div>
        <div className="sk-supp">
          <span>{inputLabel(input.state, t)}</span>
          {input.state !== "applied" && <button type="button" className="sk-link" disabled={blocked}
            onClick={() => void change(turn, async () => {
              onRetrieve((await api.takeInput(data.session, turn.attempt_id, input.input_id)).text);
            })}>{t("取回", "Take back")}</button>}
        </div>
      </div>)}
      {running && <div className="sk-run">
        <Icon name="loader" className="sk-spin" />
        <span className="sk-run__label is-live" role="status">{stageLabel(turn.stage, t)}</span>
        {Number.isFinite(asked) && <span className="sk-run__meta">{t(`已用 ${clock(elapsed(turn))}`, `${clock(elapsed(turn))} elapsed`)}</span>}
        <span className="sk-spacer" />
        <button type="button" className="sk-btn sk-btn--ghost" disabled={blocked}
          onClick={() => void change(turn, () => api.stop(data.session, turn.attempt_id))}>{t("停止分析", "Stop analysis")}</button>
      </div>}
      {waiting && <div className="sk-run is-waiting"><Icon name="clock" />
        <span className="sk-run__label" role="status">{t("等待你确认", "Waiting for you")}</span></div>}
      {ended && <div className={`sk-run${turn.state === "failed" ? " is-failed" : ""}`}>
        <Icon name={turn.state === "failed" ? "alert" : "stop"} />
        <span className="sk-run__label" role="status">{stageLabel(turn.stage, t)}</span>
        {stopMeta && <span className="sk-run__meta">{stopMeta}</span>}
      </div>}
      {answer && <Process events={events} askedAt={turn.asked_at} t={t} open={Boolean(process[turn.attempt_id])}
        toggle={() => toggleProcess(turn.attempt_id)} />}
      {turn.card && <Confirmation key={turn.card.card_id} card={turn.card} attempt={turn.attempt_id}
        session={data.session} t={t} refresh={refresh} />}
      {turn.answer_id && <FormalAnswer key={turn.answer_id} answer={answer} session={data.session} t={t}
        time={events.length ? timeOfDay(events[events.length - 1].created_at) : undefined}
        update={view => updateAnswer(data.session, view)}
        refresh={refresh} openReports={openReports} branch={() => onBranch(data.session, turn, true)} />}
    </div>{after(turn.request_id)?.map(note => <Fragment key={note.key}>{note.node}</Fragment>)}</Fragment>;
  })}
    {orphaned?.map(note => <Fragment key={note.key}>{note.node}</Fragment>)}</>;
}

/** The state of the latest round, kept next to the composer together with what can still be done about it. */
export function ComposerNotice({ data, t, redo, busy, reveal, dismissed, onDismiss }: {
  data: Conversation; t: Translate; redo: (turn: Turn) => void; busy: boolean;
  reveal: (id: string, selector: string) => void; dismissed: string; onDismiss: (key: string) => void;
}) {
  const turn = data.turns.filter(item => item.state !== "queued").at(-1);
  const answer = turn?.answer_id ? data.answers.get(turn.answer_id) : undefined;
  if (!turn) return null;
  const act = (label: string, style: string, action: () => void) =>
    <button type="button" className={`sk-btn ${style} sk-btn--sm`} onClick={action}>{label}</button>;
  // Dismissing applies to this state only; the notice returns when the round is in another state.
  const key = `${turn.attempt_id}:${turn.state}:${turn.answer_id || ""}`;
  const gotIt = (identity: string) => act(t("知道了", "Got it"), "sk-btn--ghost", () => onDismiss(identity));
  const delivered = answer ? answer.items.filter(item => item.state === "delivered").length : 0;
  const noneKept = t("本轮没有正式答复", "No formal answer this round");
  const unknownReason = t("未知原因", "Unknown reason");
  let notice: { key: string; kind: string; icon: string; text: ReactNode; acts?: ReactNode } | null = null;
  if (turn.state === "failed") notice = { key, kind: "err", icon: "alert",
    text: <><b>{t("本轮失败：", "This round failed: ")}</b>{stopReason(turn.stop_reason, t) || unknownReason}
      {!answer && t("。本轮没有正式答复", ". No formal answer this round")}</>,
    acts: <button type="button" className="sk-btn sk-btn--secondary sk-btn--sm" disabled={busy}
      onClick={() => redo(turn)}>{t("重新分析", "Run again")}</button> };
  // A round stopped by a hard limit still delivers what it had finished: its turn is committed with a stopped answer.
  else if (turn.state === "stopped" || turn.state === "cancelled" || answer?.status === "stopped") {
    const kept = delivered || answer?.product_views.length || 0;
    notice = { key, kind: "warn", icon: "stop",
      text: <><b>{turn.state === "cancelled" ? t("本轮已取消。", "This round was cancelled.") : t("本轮已停止。", "This round was stopped.")}</b>{" "}
        {kept ? t(`保留了 ${kept} 项已完成的结果`, kept === 1 ? "1 completed result kept" : `${kept} completed results kept`) : noneKept}</>,
      acts: <>{kept ? act(t("查看结果", "View results"), "sk-btn--secondary", () => reveal(turn.attempt_id, ".sk-process")) : null}
        {gotIt(key)}</> };
  } else if (turn.state === "awaiting_confirmation" && turn.card) notice = { key, kind: "info", icon: "clock",
    text: t("需要你确认口径后本轮才会继续。形成正式答复后可以另存为报告。",
      "This round continues after you confirm the approach. A report can be saved once a formal answer exists."),
    acts: act(t("转到确认卡", "Go to confirmation"), "sk-btn--secondary", () => reveal(turn.attempt_id, ".sk-ask")) };
  // Like the answer's own badge: a round that declared no requested items has unknown coverage and gets no notice.
  else if (turn.state === "committed" && answer && (answer.delivery === "partial" || answer.delivery === "none")) {
    const identity = `${answer.answer_id}:${answer.delivery}`;
    const asked = answer.items.length;
    const word = answer.delivery === "partial" ? t("部分交付", "partially delivered") : t("未交付", "not delivered");
    notice = { key: identity, kind: "info", icon: "info",
      text: asked ? t(`本轮${word}：${asked} 项所求中 ${delivered} 项已交付。`, `This round: ${word}. ${delivered} of ${asked} requested items delivered.`) :
        t(`本轮${word}。`, `This round: ${word}.`),
      acts: <>{asked ? act(t("查看缺项", "View gaps"), "sk-btn--secondary", () => reveal(answer.answer_id, ".sk-delivery")) : null}
        {gotIt(identity)}</> };
  }
  if (!notice || notice.key === dismissed) return null;
  return <div className={`sk-notice sk-notice--${notice.kind}`} role="status"><Icon name={notice.icon} />
    <div>{notice.text}</div>
    {notice.acts && <div className="sk-notice__acts">{notice.acts}</div>}</div>;
}

/** Queued messages sit on top of the composer as part of the same card. */
export function Queue({ session, turns, refresh, failure, t }: {
  session: string; turns: Turn[]; refresh: () => void; failure: (error: unknown) => void; t: Translate;
}) {
  const [editing, setEditing] = useState<{ attempt: string; expected: string; text: string }>();
  const [busy, setBusy] = useState("");
  const commands = useRef(new Map<string, string>());
  async function change(turn: Turn, action: () => Promise<unknown>) {
    setBusy(turn.attempt_id);
    try { await action(); refresh(); }
    catch (error) { failure(error); }
    finally { setBusy(""); }
  }
  function save(turn: Turn) {
    if (!editing?.text.trim()) return;
    void change(turn, async () => {
      await api.editQueued(session, turn.attempt_id, editing.expected, editing.text);
      setEditing(undefined);
    });
  }
  const queue = useRef<HTMLDivElement>(null);
  const order = turns.map(item => item.attempt_id);
  const orderKey = JSON.stringify(order);
  useEffect(() => {
    if (editing && !order.includes(editing.attempt)) setEditing(undefined);
  }, [orderKey, editing]);
  const sort = useDragSort(queue, (id, to) => {
    const turn = turns.find(item => item.attempt_id === id);
    if (!turn || busy) return;
    const key = JSON.stringify([id, to, order]);
    const command = commands.current.get(key) || crypto.randomUUID();
    commands.current.set(key, command);
    void change(turn, async () => {
      try {
        await api.reorder(session, id, command, order, to + 1);
        commands.current.delete(key);
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          commands.current.delete(key);
          refresh();
          throw new Error(t("队列已变动，请按刷新后的顺序重试。", "The queue changed. Retry with the refreshed order."));
        }
        throw error;
      }
    });
  }, orderKey, () => failure(t("队列已变动，请按刷新后的顺序重试。", "The queue changed. Retry with the refreshed order.")));
  if (!turns.length) return null;
  const from = sort.active ? turns.findIndex(item => item.attempt_id === sort.active!.id) : -1;
  /** The place of a row: while one is dragged, the place it will have once that one is dropped where it is now */
  const place = (index: number) => {
    if (!sort.active || from < 0) return turns[index].queue_position ?? index + 1;
    if (index === from) return sort.active.to + 1;
    const rank = index < from ? index : index - 1;
    return rank < sort.active.to ? rank + 1 : rank + 2;
  };
  return <div ref={queue} className={`sk-queue${sort.active ? " is-sorting" : ""}`}>
    <span role="status" className="sk-sr">{sort.active &&
      t(`第 ${sort.active.to + 1} 位，共 ${turns.length} 位`, `Position ${sort.active.to + 1} of ${turns.length}`)}</span>
    <div className="sk-queue__label"><Icon name="queue" /><span>{sort.active
      ? t("拖到要发的位置后松开。当前分析不受影响", "Drop where it should be sent. The current analysis is not affected")
      : t("已排队 · 当前分析结束后依次发送", "Queued · sent in order after the current analysis")}</span></div>
    {turns.map((turn, index) => editing?.attempt === turn.attempt_id ?
      <div className="sk-queue__item is-editing" key={turn.attempt_id}>
        <input className="sk-input" aria-label={t("编辑排队消息", "Edit queued message")} value={editing.text} autoFocus
          onChange={event => setEditing({ ...editing, text: event.target.value })}
          onKeyDown={event => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); save(turn); }
            if (event.key === "Escape") setEditing(undefined);
          }} />
        <button type="button" className="sk-btn sk-btn--primary sk-btn--sm" disabled={busy === turn.attempt_id || !editing.text.trim()}
          onClick={() => save(turn)}>{t("保存", "Save")}</button>
        <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" onClick={() => setEditing(undefined)}>{t("取消", "Cancel")}</button>
      </div> :
      <div className={`sk-queue__item${sort.active?.id === turn.attempt_id ? " is-dragging" : ""}`}
        data-block={turn.attempt_id} key={turn.attempt_id}>
        {!editing && turns.length > 1 && <button type="button" className="sk-grip" aria-disabled={Boolean(busy)}
          data-tip={t("拖动调整顺序", "Drag to reorder")}
          aria-label={t(`调整第 ${index + 1} 条消息的顺序`, `Reorder queued message ${index + 1}`)}
          {...sort.grip(turn.attempt_id, () => {})}><Icon name="grip" className="ic-14" /></button>}
        <span className="sk-queue__text">{turn.question}</span>
        <span className="sk-queue__state">{t(`第 ${place(index)} 位`, `Position ${place(index)}`)}</span>
        {turn.queue_editable && <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" disabled={busy === turn.attempt_id}
          onClick={() => setEditing({ attempt: turn.attempt_id, expected: turn.question, text: turn.question })}>{t("编辑", "Edit")}</button>}
        <button type="button" className="sk-btn sk-btn--ghost sk-btn--sm" disabled={busy === turn.attempt_id}
          onClick={() => void change(turn, () => api.stop(session, turn.attempt_id))}>{t("移除", "Remove")}</button>
        <button type="button" className="sk-btn sk-btn--secondary sk-btn--sm" disabled={busy === turn.attempt_id}
          onClick={() => {
            const command = commands.current.get(turn.attempt_id) || crypto.randomUUID();
            commands.current.set(turn.attempt_id, command);
            void change(turn, async () => {
              await api.prioritize(session, turn.attempt_id, command);
              commands.current.delete(turn.attempt_id);
            });
          }}>{t("立即发送", "Send now")}</button>
      </div>)}
  </div>;
}
