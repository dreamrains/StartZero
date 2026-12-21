"""Model methods use table result references as versioned inputs."""

from data_kratos.contracts.errors import Invalid
from data_kratos.analysis import _outlook

TRAIN = "model.train@1"
APPLY = "model.apply@1"
EXPLAIN = "model.explain@1"
SHAP = "model.shap@1"
PERM = "model.permutation@1"
RESPONSE = "model.response@1"
KMEANS = "cluster.kmeans@1"
WARD = "cluster.ward@1"
DBSCAN = "cluster.dbscan@1"
PCA = "project.pca@1"
RFM = "segment.rfm@1"
MOVE = "segment.migration@1"

COMMON = dict(input="表别名", id="保留的身份列", units="列名到单位的映射，复用须与原单位相同")
FEATURES = dict(**COMMON, features="有序特征列名数组")
SPECS = {
    TRAIN: (
        "留出预测",
        "预测与训练均值等同样本比误差。entity 整个实体留出，time 按时间，future_new 留出截止起新实体的全部合格记录。调整关联用统计回归",
        dict(
            **FEATURES,
            target="目标列",
            task="classification 或 regression",
            split="row 可交换行，entity 整体留出实体，time 按 time 和 cutoff 留出，future_new 再按 entity 排除截止前出现过的实体，保留新实体的多条记录。明确全量重训才用 full",
            entity="实体键列",
            time="预测时点列",
            cutoff="时间留出起点 ISO",
            mature="标签成熟日期列，另给 as_of",
            as_of="真值观察截止 ISO",
            available="特征到可用日期列映射，晚于 time 排除",
            fraction="留出比例默认0.2",
            categorical="类别特征数组",
            references="参照映射",
            interactions="数值交互列对数组",
            pca="维数或累计方差比例",
            candidates="数组，元素为算法名或对象 {algorithm,alpha,ratio,penalty,threshold}。回归 ols/ridge/lasso/elasticnet，分类 logistic（penalty=none/l1/l2/elasticnet，C=1/alpha，二元阈值默认0.5）。共用 forest/boost。auto/gbrt=boost，linear=elasticnet",
            positive="正类原值",
            seed="默认42",
            cv="训练内折数，单候选默认不分折，多候选默认3",
            metric="mae/rmse/r2 或 accuracy/macro_f1",
            group="留出分组评价列",
            name="模型显示名",
            window="目标观察窗口说明",
        ),
        dict(
            target="金额",
            features=["活跃"],
            split="entity",
            entity="客户",
            task="regression",
            candidates=["ols", "ridge"],
        ),
    ),
    APPLY: (
        "模型复用",
        "指定预测表或成员表旧版，对新表打分或固定中心/规则分群，不重训",
        dict(
            **COMMON,
            model="旧 predictions、全量 membership 或 members 表别名，input 为新表别名",
            mapping="旧特征、预测时点和可用日期等原列名到新列名",
            start="明细RFM新窗口起点",
            cutoff="明细RFM新截止",
            recent_start="明细RFM新R起点",
            roster="新一期明细对应的名单表别名，不能沿用旧名单",
            complete="明确新一期覆盖完整时才给未购零",
        ),
        dict(input="orders", model="old"),
    ),
}


SAMPLE = dict(
    input="指定旧 predictions 表别名", rows="原表行号数组，从1开始", ids="保留的对象ID数组", chart="true 同时交图"
)
AXIS = dict(**SAMPLE, label="原始类别，省略交真实全部输出", scale="分类 probability(百分点) 或 score(分数)")
SPECS.update(
    {
        EXPLAIN: (
            "原生解释",
            "指定预测版本解释或用 metrics=true 对照一至多版留出指标与基准，不重训",
            dict(**SAMPLE, label="原标签", metrics="true 时 inputs 仅给各训练版 predictions，input 指首版。按实际评分成员、真值和口径核可比性，交指标表"),
            dict(input="old"),
        ),
        SHAP: (
            "SHAP贡献",
            "指定预测版本、类别与背景，局部和整体贡献或依赖图",
            dict(
                **AXIS,
                method="auto 优先专用，special 仅专用，exact 原字段枚举，permutation 原字段排列近似",
                background="训练原行号数组",
                background_size="默认训练前80行",
                seed="默认42",
                rounds="近似双向轮数，默认8",
                budget="通用解释预测行预算，默认100000",
                feature="另给此特征依赖图",
            ),
            dict(input="old", label=1, ids=[605], chart=True),
        ),
        PERM: (
            "留出置换",
            "指定模型留出性能对特征或组的依赖",
            dict(
                input="原留出预测表别名",
                groups="特征组数组，如 [[A,B],[C]]",
                repeats="重复次数默认5",
                seed="默认42",
                metric="accuracy/macro_f1/mae/rmse/r2",
                chart="是否画图",
            ),
            dict(input="old"),
        ),
        RESPONSE: (
            "PDP 与 ICE",
            "指定预测版本，单项替换后的平均和逐人响应",
            dict(**AXIS, feature="原字段", grid="网格值数组"),
            dict(input="old", feature="x", grid=[1, 2, 3]),
        ),
    }
)


CLUSTER = dict(**FEATURES, profile="画像对照数值列数组", chart="是否同时交图")
DISTANCE = dict(**CLUSTER, standardize="默认true，原单位距离用false")
SPECS.update(
    {
        KMEANS: (
            "KMeans分群",
            "标准化分群、画像或群数稳定性比较，固定中心可复用",
            dict(
                **CLUSTER,
                k="指定群数，省略仅比较候选",
                candidates="群数数组",
                fraction="重抽比例默认0.8",
                repeats="重抽次数",
                pca="先降维，给维数或方差比例",
            ),
            dict(features=["R", "F", "M"], id="客户", k=3),
        ),
        WARD: (
            "Ward 层次聚类",
            "欧氏距离凝聚，按群数或高度切树，交树状图和成员",
            dict(**DISTANCE, k="群数", height="切树高度，含等号，与k二选一"),
            dict(features=["x"], k=2, chart=True),
        ),
        DBSCAN: (
            "DBSCAN 密度分群",
            "给定尺度和邻域，核核心、边界与噪声。前后对照用两版成员表做迁移",
            dict(**DISTANCE, eps="欧氏半径，必填", min_samples="含自身的最少邻居数，必填"),
            dict(features=["x", "y"], eps=0.57, min_samples=4, standardize=False),
        ),
        PCA: (
            "PCA 投影",
            "查看方差与方向，按已有群号投影，不改成员",
            dict(**DISTANCE, pca="维数或累计方差比例", dimensions="投影图默认2，可给3", color="原群号列"),
            dict(features=["x", "y"], pca=2, chart=True),
        ),
        RFM: (
            "RFM 分层",
            "交易净额或汇总值，精确条件名单、同值分档，规则可复用",
            dict(
                **FEATURES,
                line_id="明细行去重核对键",
                order="明细订单键；汇总时省略，features 按 R F M 顺序",
                date="交易时刻列",
                amount="同币净额列，退款记负还原至原订单",
                cancelled="0/1取消列",
                cutoff="截止时刻含，ISO",
                start="窗口起点含",
                recent_start="R起始时刻",
                roster="可选名单表别名",
                complete="完整覆盖才给未购零",
                rules="条件数组，每项[指标R/F/M,lt/le/eq/ge/gt,数值]，全部满足",
                bins="分位档数",
            ),
            dict(id="客户", features=["R", "F", "M"], rules=[["R", "le", 30], ["M", "ge", 1000]]),
        ),
        MOVE: (
            "跨期迁移",
            "对照两版成员表，按唯一身份核跨期迁移、进出或 DBSCAN 改参前后角色与噪声，重训仅核重叠",
            dict(input="首期成员表别名", after="次期成员表别名", chart="是否画图"),
            dict(input="before", after="after"),
        ),
    }
)


SPECS.update(_outlook.SPECS)


def validate(a, frames):
    if len(frames) == 1 and "input" not in a:
        a = dict(a, input=next(iter(frames)))
    if a.get("input") not in frames:
        raise Invalid("input 请指定表别名", ["args", "input"])
    return a


def methods(method):
    result = {}
    for key, (title, hint, params, example) in SPECS.items():
        inputs = (("orders", "source:orders:v1"),)
        if key == APPLY:
            inputs += (("old", "result:execution_id:predictions"),)
        elif key == MOVE:
            inputs = (("before", "result:first:members"), ("after", "result:second:members"))
        elif key in (EXPLAIN, SHAP, PERM, RESPONSE):
            inputs = (("old", "result:execution_id:predictions"),)
        result[key] = method(
            key,
            title,
            hint,
            tuple(key.split("@")[0].split(".")),
            hint,
            "未来预测没有真值，不能作为已验证误差" if key == "time.compare@1" else
            "查已有实测时优先使用原观测，不以模型替代" if key in _outlook.SPECS else
            "多个模型匹配且对象不明确时先确认，不替换用户指定版本",
            {k: dict(description=v) for k, v in params.items()},
            "summary 和可分页导出的表，复用绑定实际 predictions 或 members 的 result 引用",
            "缺少必要条件说明未验证范围，不自动换方法",
            example,
            validate,
            compute,
            inputs,
        )
    return result


def compute(key, frames, a, prior, audit, cancelled=None):
    from data_kratos.analysis import _prediction as p

    f = frames[a["input"]].reset_index(drop=True)
    if key in _outlook.SPECS:
        return _outlook.run(key, f, a, prior, audit, cancelled)
    if key == EXPLAIN and a.get("metrics") is True:
        return p.registered_metrics(frames, prior, a["input"])
    if key in (EXPLAIN, SHAP, PERM, RESPONSE):
        p.check("model" in prior, "请选择实际监督模型的预测表")
        from data_kratos.analysis._model_explain import explain

        return explain(key.split(".")[1].split("@")[0], prior, a)
    if key == TRAIN:
        return p.train(f, a, audit)
    if key == APPLY:
        options = prior["options"]
        mapping = a.get("mapping", {})
        p.check(len(set(mapping.values())) == len(mapping), "列映射须一一对应")
        missing = [src for key, src in mapping.items() if src not in f and key not in options.get("profile", [])]
        p.check(not missing, f"映射的输入列不存在：{missing}")
        relevant = options.get("features", ["R", "F", "M"]) + [options.get("amount")]
        for c, u in options.get("units", {}).items():
            if c in relevant and a.get("units", {}).get(mapping.get(c, c)) != u:
                raise ValueError(f"{c} 单位未确认或不同")
        for c in relevant:
            if mapping.get(c, c) in a.get("units", {}) and c not in options.get("units", {}):
                raise ValueError(f"{c} 训练单位未确认")
        rename = {v: k for k, v in mapping.items()}
        if prior.get("kind") == "rfm" and "order" in options and options["id"] in mapping:
            # Detail and roster share the current identity column. Only the
            # transaction fields are renamed back to their training names.
            identity = mapping[options["id"]]
            rename.pop(identity)
            a = dict(a, id=a.get("id", identity))
        f = f.rename(columns=rename)
        if a.get("id") in rename:
            a = dict(a, id=rename[a["id"]])
        p.check(f.columns.is_unique, "列映射冲突")
        if "model" in prior:
            return p.apply(prior, f, a)
    from data_kratos.analysis import _segments

    if key == MOVE:
        for state, name in zip(prior, (a["input"], a["after"])):
            if state.get("kind") == "dbscan":
                state["assignments"] = p.records(frames[name][["identity", "group", "role", "neighbors"]])
        return _segments.migrate(prior, a)
    if prior:
        p.check(prior["kind"] in ("rfm", "kmeans"), "此分群不能直接外推，可读历史成员或明确重算")
        options = prior["options"].copy()
        if prior["kind"] == "rfm" and "order" in options:
            p.check("cutoff" in a and "start" in a, "请给新明细的统计截止和窗口起点")
            for key in ("roster", "complete", "recent_start"):
                options.pop(key, None)
        a = {**options, **a}
    kind = prior["kind"] if prior else key.split(".")[1].split("@")[0]
    if kind == "rfm":
        if "roster" in a:
            p.check(a["roster"] in frames, f"名单表别名不存在：{a['roster']}")
        return _segments.rfm(f, a, prior, frames.get(a.get("roster")))
    return _segments.cluster(kind, f, a, audit, prior)


def pack(state):
    import base64
    import json
    import skops.io

    model = state.get("model")
    content = {k: v for k, v in state.items() if k != "model"}
    if model is not None:
        content["estimator"] = base64.b64encode(skops.io.dumps(model)).decode()
    return json.dumps(clean(content), ensure_ascii=False, allow_nan=False).encode()


def unpack(data):
    import base64
    import json
    import skops.io

    state = json.loads(data)
    if "estimator" in state:
        state["model"] = skops.io.loads(
            base64.b64decode(state.pop("estimator")), trusted=["sklearn.tree._tree.Tree"]
        )
    return state


def clean(v):
    import math
    import numpy as np
    import pandas as pd

    if isinstance(v, dict):
        return {str(k): clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, np.ndarray)):
        return [clean(x) for x in v]
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and not math.isfinite(v) or pd.isna(v):
        return None
    if isinstance(v, (str, float, int, bool)):
        return v
    return str(v)


def display(frame):
    import json

    def cell(x):
        value = clean(x)
        return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value

    return frame.map(cell)
