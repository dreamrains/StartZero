import { Fragment } from "react";
import type { ResultMeta } from "./result-meta";
import { DataTable, Icon, scalar, type Translate } from "./ui";

type Stats = NonNullable<ResultMeta["stats"]>;
type Model = Stats & {
  split?: string; train?: number; holdout?: number; excluded?: number; classes?: unknown[];
  split_options?: Record<string, unknown>; training_source?: string;
};

// The model card opens the reading flow of an answer that trained a model: which target, trained on what,
// split how, validated on whom. It shows only what the training registered; the record under
// Sources and evidence keeps the complete method details.
export function ModelCard({ stats, source, t }: { stats: Model; source?: string; t: Translate }) {
  const options = stats.split_options ?? {};
  const share = options.fraction == null ? "" : `${Math.round(Number(options.fraction) * 100)}%`;
  const cutoff = options.cutoff == null ? "" : String(options.cutoff);
  const entity = options.entity == null ? "" : String(options.entity);
  const split = {
    row: t(`按行随机留出${share && ` ${share}`}`, `Random rows${share && ` ${share}`} held out`),
    entity: t(`按「${entity}」留出${share && ` ${share}`}`, `Grouped by ${entity}${share && `, ${share}`} held out`),
    time: t(`按时间前推${cutoff && ` · 截止 ${cutoff}`}`, `Forward in time${cutoff && ` · from ${cutoff}`}`),
    future_new: t(`按时间前推 · 只评新身份${cutoff && ` · 截止 ${cutoff}`}`, `Forward in time · new identities only${cutoff && ` · from ${cutoff}`}`),
    full: t("全量训练，无留出", "All rows, no holdout"),
  }[stats.split ?? ""] ?? String(stats.split ?? "");
  const validated = !stats.prediction ? t("未作留出验证", "Not validated on held-out rows") :
    stats.split === "future_new" ? (cutoff ? t(`截止 ${cutoff} 后首次出现的身份`, `Identities first seen after ${cutoff}`) :
                                    t("截止点之后首次出现的身份", "Identities first seen after the cutoff")) :
    stats.split === "time" ? (cutoff ? t(`截止 ${cutoff} 之后的记录`, `Rows after ${cutoff}`) :
                              t("截止点之后的记录", "Rows after the cutoff")) :
    stats.holdout == null ? t("留出的行", "Held-out rows") :
    t(`未参与训练的 ${stats.holdout} 行`, `${stats.holdout} rows not used in training`);
  const classes = Array.isArray(stats.classes) && stats.classes.length ? `（${stats.classes.join(" / ")}）` : "";
  const size = [stats.train != null && t(`训练 ${stats.train} 行`, `${stats.train} training rows`),
    stats.holdout != null && t(`留出 ${stats.holdout} 行`, `${stats.holdout} held-out rows`),
    Number(stats.excluded) > 0 && t(`另有 ${stats.excluded} 行未参与`, `${stats.excluded} rows not used`)]
    .filter(Boolean).join(" · ");
  const name = options.name ?? stats.target;
  const rows: [string, unknown][] = [
    [t("目标", "Target"), stats.target == null ? undefined : [stats.target, classes].join("")],
    [t("训练来源", "Training source"), source],
    [t("切分", "Split"), split], [t("验证对象", "Validated on"), validated], [t("规模", "Size"), size],
  ];
  return <div className="sk-block sk-model sz-model-card">
    <div className="sk-model__head">
      <span className="sk-model__name">{name ? t(`模型「${name}」`, `Model “${name}”`) : t("模型", "Model")}</span>
      {stats.version && <span className="sk-badge sk-mono">{stats.version}</span>}
      {stats.prediction && <span className="sk-result__note">{t("最终留出上的结果", "Result on the final holdout")}</span>}
    </div>
    <dl className="sk-dl sk-model__dl">{rows.filter(([, value]) => value != null && value !== "").map(([name, value]) =>
      <Fragment key={name}><dt>{name}</dt><dd>{String(value)}</dd></Fragment>)}</dl>
    <Validation stats={stats} t={t} />
    {Array.isArray(stats.limits) && stats.limits.length > 0 && <div className="sk-notice sk-notice--warn">
      <Icon name="alert" /><div>{stats.limits.map((limit, i) =>
        typeof limit === "string" && <p key={i}>{limit}</p>)}</div></div>}
  </div>;
}

function Validation({ stats, t }: { stats: Stats; t: Translate }) {
  const { prediction, baseline } = stats;
  if (!prediction) return null;
  const labels = prediction.classes?.map(item => String(item.label));
  const grid = prediction.confusion;
  const axes = t("行是真实类别，列是预测类别", "Rows are actual classes, columns are predictions");
  const metrics = [
    ["n", t("有效样本", "Valid rows")], ["accuracy", t("准确率", "Accuracy")],
    ["macro_f1", "Macro F1"], ["mae", "MAE"], ["rmse", "RMSE"], ["r2", "R²"],
    ["bias", t("偏差", "Bias")],
  ].filter(([key]) => Object.hasOwn(prediction, key));
  return <>
    {metrics.length > 0 && <DataTable compact format label={t("留出验证", "Holdout validation")}
      unknown={t("未知", "Unknown")} columns={[t("留出验证", "Holdout validation"), ...metrics.map(([, label]) => label)]}
      rows={[[t("模型", "Model"), ...metrics.map(([key]) => prediction[key])],
        ...(baseline ? [[t("基准", "Baseline"), ...metrics.map(([key]) => baseline[key])]] : [])]} />}
    {prediction.reason && <p className="sk-hint">{prediction.reason}</p>}
    {labels && grid && <div className="sk-table-wrap sz-table-scroll">
      <div className="sk-xtab__axes sk-hint">{axes}</div>
      <table className="sk-table sk-table--compact sk-xtab sz-confusion" aria-label={axes}>
        <thead><tr><th scope="col">{t("真实 / 预测", "Actual / predicted")}</th>
          {labels.map((label, i) => <th key={i} scope="col">{label}</th>)}</tr></thead>
        <tbody>{grid.map((row, i) => <tr key={i}><th scope="row">{labels[i]}</th>
          {row.map((cell, j) => <td key={j} className={i === j ? "is-hit" : undefined}>{cell}</td>)}</tr>)}</tbody>
      </table>
    </div>}
  </>;
}

// The execution record is already delivered with the answer. Never look up a
// model, infer a split from the table, or reconstruct a metric from a preview.
export function MethodDetails({ meta, method, t }: { meta: ResultMeta; method?: string; t: Translate }) {
  const stats = meta.stats;
  if (!stats || !method) return null;
  if (!/^(model|cluster|segment|project|plan|time|curve|compare|design|estimate|regression)\./.test(method)) return null;
  const model = method.startsWith("model.");
  const fields = model ? [
    ["target", t("目标", "Target")], ["training_source", t("训练来源", "Training source")],
    ["split", t("切分", "Split")], ["train", t("训练样本", "Training rows")],
    ["holdout", t("留出样本", "Holdout rows")], ["baseline_rule", t("基准", "Baseline")],
    ["positive", t("正类", "Positive class")], ["threshold", t("阈值", "Threshold")],
    ["feature", t("特征", "Feature")], ["scale", t("尺度", "Scale")],
    ["valid", t("有效", "Valid")], ["failed", t("失败", "Failed")],
  ] : /^(cluster|segment|project)\./.test(method) ? [
    ["version", t("版本", "Version")], ["training_source", t("训练来源", "Training source")],
    ["valid", t("有效样本", "Valid rows")], ["requested", t("所求群数", "Requested clusters")],
    ["clusters", t("实际群数", "Actual clusters")], ["noise", t("噪声点", "Noise points")],
    ["unassigned", t("未分配", "Unassigned")], ["dimensions", t("投影维数", "Projection dimensions")],
    ["cumulative", t("累计解释比例", "Cumulative explained variance")],
    ["comparable", t("可比较样本", "Comparable rows")], ["versions", t("对照版本", "Compared versions")],
  ] : method.startsWith("plan.") ? [
    ["status", t("求解状态", "Solution status")], ["stop", t("停止原因", "Stop reason")],
    ["gap", t("求解间隙", "Optimality gap")], ["selected", t("入选方案", "Selected plan")],
    ["opportunity_loss", t("机会损失", "Opportunity loss")],
  ] : method.startsWith("time.") || method.startsWith("curve.") ? [
    ["target", t("目标", "Target")], ["cutoff", t("截止", "Cutoff")],
    ["validation", t("验证", "Validation")], ["fits", t("拟合次数", "Fits")],
  ] : /^(compare|design|estimate|regression)\./.test(method) ? [
    ["design", t("设计", "Design")], ["test", t("检验", "Test")], ["method", t("方法", "Method")],
    ["direction", t("方向", "Direction")], ["n", t("样本量", "Sample size")],
    ["difference", t("差值", "Difference")], ["ci95", t("95% 区间", "95% interval")],
    ["interval_reason", t("区间说明", "Interval note")], ["p_two_sided", t("双侧 p 值", "Two-sided p")],
    ["power", t("功效", "Power")], ["observations", t("观察数", "Observations")],
  ] : [];
  const rows = fields.filter(([key]) => Object.hasOwn(stats, key) &&
    (stats[key] == null || typeof stats[key] !== "object" || Array.isArray(stats[key]) && stats[key].every(v => typeof v !== "object")));
  return <div className="sz-method-details">
    {model && stats.version && <div className="sk-model sk-model__head sz-model-head">
      <span className="sk-model__name">{t("模型版本", "Model version")}</span>
      <span className="sk-badge">{stats.version}</span>
    </div>}
    {!!rows.length && <dl className="sk-dl sk-model__dl sz-method-fields">{rows.map(([key, label]) =>
      <Fragment key={key}><dt>{label}</dt><dd>{stats[key] == null ? t("未知", "Unknown") : scalar(stats[key])}</dd></Fragment>)}</dl>}
    {method === "model.train@1" && <Validation stats={stats} t={t} />}
    {Array.isArray(stats.limits) && stats.limits.map((limit, i) =>
      typeof limit === "string" && <p className="sk-hint" key={i}>{limit}</p>)}
  </div>;
}
