"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, errorText, type Answer, type Card, type CardReply, type Event, type Source, type Turn } from "./api";
import { FormalAnswer } from "./answer";
import { Icon, IconButton, type Translate } from "./ui";

type Conversation = {
  session: string;
  turns: Turn[];
  events: Event[];
  sources: Source[];
  answers: Map<string, Answer>;
};

export function useConversation(session: string, connected: boolean, version: number, onFailure: (error: unknown) => void) {
  const [data, setData] = useState<Conversation>();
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
        onFailure(error);
      }
      if (active) timer = setTimeout(poll, 700);
    }

    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [session, connected, version, onFailure]);
  return { data: data?.session === session ? data : undefined, updateAnswer };
}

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
    <p role="status">{t("这张确认卡当前不可读", "This confirmation is no longer available")}</p>
    {cancelButton}{error && <p role="alert">{error}</p>}
  </aside>;
  const question = card.questions[index];
  if (!question) return null;
  const complete = Boolean(text[question.id]?.trim() || choices[question.id] || multiChoices[question.id]?.length);
  async function submit(useCurrent = false) {
    if (!complete || busy) return;
    setError("");
    if (!useCurrent && index + 1 < card.questions.length) { setIndex(index + 1); return; }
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
  return <section className="sk-ask" aria-label={t("提问卡", "Confirmation card")}>
    <div className="sk-ask__head"><Icon name="help" />{t("需要你确认", "Your input is needed")}
      <span className="sk-ask__step">{index + 1} / {card.questions.length}</span>
    </div>
    <fieldset className="sz-plain-fieldset" key={question.id}>
      <legend className="sk-ask__q">{question.question}</legend>
      {question.impact && <p className="sk-ask__why">{question.impact}</p>}
      {question.options.map(option => <label className="sk-opt" key={option.id}>
        <input type={question.kind === "multi" ? "checkbox" : "radio"} className="sk-opt__in"
          name={`${card.card_id}-${question.id}`} value={option.id}
          checked={question.kind === "multi" ? Boolean(multiChoices[question.id]?.includes(option.id)) : choices[question.id] === option.id}
          onChange={event => {
            if (question.kind === "multi") {
              const prior = multiChoices[question.id] || [];
              const next = event.currentTarget.checked ? [...prior, option.id] : prior.filter(id => id !== option.id);
              setMultiChoices({ ...multiChoices, [question.id]: next });
              return;
            }
            setChoices({ ...choices, [question.id]: option.id });
            setText({ ...text, [question.id]: "" });
          }} />
        <span className="sk-check" aria-hidden="true" /><span className="sk-opt__body">{option.label}</span>
      </label>)}
      <label className="sz-field">{question.kind === "multi" ? t("补充说明", "Additional details") :
        t("用自己的话回答", "Answer in your own words")}
        <textarea rows={2} className="sk-input" value={text[question.id] || ""} onChange={event => {
          setText({ ...text, [question.id]: event.target.value });
          setChoices({ ...choices, [question.id]: "" });
        }} />
      </label>
    </fieldset>
    {error && <p role="alert" className="sk-ask__err">{error}</p>}
    <div className="sk-ask__foot">
      {cancelButton}
      {index > 0 && <button className="sk-btn sk-btn--ghost" onClick={() => setIndex(index - 1)}>{t("上一题", "Back")}</button>}
      <button className="sk-btn sk-btn--primary" disabled={busy || !complete} onClick={() => void submit()}>
        {index + 1 < card.questions.length ? t("下一题", "Next") : t("提交答复", "Submit confirmation")}</button>
      {adopt && <button className="sk-btn sk-btn--secondary" disabled={busy} onClick={() => void submit(true)}>
        {t("按当前来源版本继续", "Continue with current source versions")}</button>}
    </div>
  </section>;
}

export function isRunning(turn: Turn) {
  return ["queued", "running", "drafted", "committing"].includes(turn.state);
}

export function stageLabel(stage: string, t: Translate) {
  const labels: Record<string, string> = {
    queued: t("排队中", "Queued"), processing: t("处理中", "Processing"), computing: t("计算中", "Computing"),
    computed: t("计算完成", "Computed"), execution_failed: t("计算失败", "Computation failed"),
    exporting: t("生成文件", "Preparing files"), exported: t("文件已生成", "Files prepared"),
    export_partial: t("部分文件已生成", "Some files prepared"), export_failed: t("文件生成失败", "File generation failed"),
    reviewing: t("审核中", "Reviewing"), review_failed: t("审核未完成", "Review incomplete"),
    awaiting_confirmation: t("等待确认", "Waiting for confirmation"), committed: t("已提交", "Submitted"),
    stopped: t("已停止", "Stopped"), cancelled: t("已取消", "Cancelled"), failed: t("失败", "Failed"),
    superseded: t("已替换", "Superseded"),
  };
  return labels[stage] || stage;
}

function Process({ events, t }: { events: Event[]; t: Translate }) {
  const stages = events.filter(event => event.kind === "progress" && event.payload.stage);
  if (!stages.length) return null;
  return <details className="sz-details sz-process">
    <summary className="sk-process__btn"><Icon name="activity" />{t("运行过程", "Run timeline")}</summary>
    <ol>{stages.map((event, i) => {
      const duration = i > 0 ? (Date.parse(event.created_at) - Date.parse(stages[i - 1].created_at)) / 1000 : 0;
      return <li key={event.seq}>{stageLabel(event.payload.stage || "", t)} <span>{Math.max(0, duration).toFixed(1)}s</span></li>;
    })}</ol>
  </details>;
}

export function ConversationView({ data, t, refresh, failure, onRetrieve, onBranch, updateAnswer }: {
  data: Conversation; t: Translate; refresh: () => void; failure: (error: unknown) => void; onRetrieve: (text: string) => void;
  onBranch: (session: string, turn: Turn, includeAnswer: boolean) => void;
  updateAnswer: (session: string, answer: Answer) => void;
}) {
  const [busy, setBusy] = useState("");
  const [editing, setEditing] = useState<{ attempt: string; expected: string; text: string }>();
  const commands = useRef(new Map<string, string>());
  async function change(turn: Turn, action: () => Promise<unknown>) {
    setBusy(turn.attempt_id);
    try { await action(); refresh(); }
    catch (error) { failure(error); }
    finally { setBusy(""); }
  }
  function sendNow(turn: Turn) {
    const command = commands.current.get(turn.attempt_id) || crypto.randomUUID();
    commands.current.set(turn.attempt_id, command);
    return change(turn, async () => {
      await api.prioritize(data.session, turn.attempt_id, command);
      commands.current.delete(turn.attempt_id);
    });
  }
  return <>{data.turns.map(turn => {
    const answer = turn.answer_id ? data.answers.get(turn.answer_id) : undefined;
    const events = data.events.filter(event => event.attempt_id === turn.attempt_id);
    const running = isRunning(turn);
    const queued = turn.state === "queued";
    const edit = queued && editing?.attempt === turn.attempt_id ? editing : undefined;
    const blocked = busy === turn.attempt_id;
    const hasStatus = running || (!answer && !turn.card);
    return <div className="sk-turn" id={turn.attempt_id} data-request={turn.request_id} key={turn.request_id}>
      <div className="sk-user"><div className="sk-bubble sz-lines">{edit ?
        <form onSubmit={event => {
          event.preventDefault();
          void change(turn, async () => {
            await api.editQueued(data.session, turn.attempt_id, edit.expected, edit.text);
            setEditing(undefined);
          });
        }}>
          <textarea className="sk-input" aria-label={t("编辑排队消息", "Edit queued message")} value={edit.text}
            onChange={event => setEditing({ ...edit, text: event.target.value })} />
          <button className="sk-btn sk-btn--ghost" type="button" onClick={() => setEditing(undefined)}>{t("取消编辑", "Cancel edit")}</button>
          <button className="sk-btn sk-btn--primary" disabled={blocked || !edit.text.trim()}>{t("保存", "Save")}</button>
        </form> : turn.question}</div>
        {answer && <div className="sk-actions">
          <IconButton icon="pencil" label={t("编辑并从此处新建分支会话", "Edit in a new branch")}
            action={() => onBranch(data.session, turn, false)} />
        </div>}
      </div>
      {turn.inputs.filter(input => input.state !== "retrieved").map(input => <div className="sk-user" key={input.input_id}>
        <div className="sk-bubble sz-lines">{input.text}
          <div className="sk-hint">{input.state === "applied" ? t("已用于分析", "Used in analysis") :
            input.state === "follow_up" ? t("待处理的后续输入", "Follow-up input") : t("待补充", "Supplement pending")}
          {input.state !== "applied" && <button className="sk-btn sk-btn--ghost" disabled={blocked}
            onClick={() => void change(turn, async () => {
              onRetrieve((await api.takeInput(data.session, turn.attempt_id, input.input_id)).text);
            })}>{t("取回", "Retrieve")}</button>}</div>
        </div></div>)}
      {hasStatus && <div className="sk-run">
        <span className="sk-run__label" role="status"><Icon name={running ? "loader" : "stop"}
          className={running ? "sk-spin" : ""} />{stageLabel(turn.stage, t)}</span>
        {queued && turn.queue_position !== null && <span className="sk-run__meta">{turn.queue_position}</span>}
        {!running && turn.stop_reason && <span className="sk-run__meta">{turn.stop_reason === "effect_unknown" ?
          t("执行效果未知", "Execution effect unknown") : turn.stop_reason === "interrupted" ?
            t("运行已中断", "Run interrupted") : turn.stop_reason}</span>}
        <span className="sk-spacer" />
        {queued && turn.queue_editable && !edit && <button className="sk-btn sk-btn--ghost" disabled={blocked}
          onClick={() => setEditing({ attempt: turn.attempt_id, expected: turn.question, text: turn.question })}>{t("编辑", "Edit")}</button>}
        {queued && <button className="sk-btn sk-btn--ghost" disabled={blocked}
          onClick={() => void sendNow(turn)}>{t("立即发送", "Send now")}</button>}
        {running && <button className="sk-btn sk-btn--ghost" disabled={blocked}
          onClick={() => void change(turn, () => api.stop(data.session, turn.attempt_id))}>
          {queued ? t("移出队列", "Remove from queue") : t("停止分析", "Stop analysis")}</button>}
      </div>}
      <Process events={events} t={t} />
      {turn.card && <Confirmation key={turn.card.card_id} card={turn.card} attempt={turn.attempt_id}
        session={data.session} t={t} refresh={refresh} />}
      {turn.answer_id && <FormalAnswer key={turn.answer_id} answer={answer} session={data.session} t={t}
        update={view => updateAnswer(data.session, view)}
        branch={() => onBranch(data.session, turn, true)} />}
    </div>;
  })}</>;
}
