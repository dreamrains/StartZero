"""Curve, time and decision methods registered through the model execution path."""

SPECS = {}
BASE = dict(input="表别名", units="列名到单位", chart="需要图时 true")
CURVES = dict(
    power="幂律",
    exponential="指数",
    log="对数",
    mixed="幂律乘指数，明确指定",
    platform="带平台指数衰减",
    saturation="零起点饱和响应",
    logistic="Logistic 累计增长",
    gompertz="Gompertz 非对称增长",
    linear="直线",
)
C = dict(
    **BASE,
    x="数值横轴列或时间列",
    y="响应列",
    origin="时间横轴起点ISO",
    unit="经过单位 D/h/s",
    weight="拟合损失权重列",
    at="另估位置数值数组",
    retention="正日龄留存为true",
    scale="比例上限1或100",
    group="分组列",
    candidates="候选数组 " + "/".join(CURVES),
)
for n, t in {**CURVES, "compare": "多曲线比较"}.items():
    SPECS[f"curve.{n}@1"] = (
        t,
        "单变量拟合与外推" + ("，留存默认幂律、指数、对数" if n == "compare" else ""),
        C if n == "compare" else {k: v for k, v in C.items() if k != "candidates"},
        dict(x="age", y="rate", at=[30], retention=True),
    )
SPECS["curve.cohorts@1"] = (
    "留存批次",
    "按日龄成熟度对照等权、人数加权、共同批次或逐批截断验证",
    dict(
        **BASE,
        metrics="[{column,position:日龄,weight:人数列可省略}]",
        start="批次起日列",
        offset="D1距起日天数，默认1",
        cutoff="提取日ISO",
        zeros="include/exclude",
        blind="给[7,30]逐批盲验",
        scale="比例上限1或100",
        candidates=C["candidates"],
    ),
    dict(metrics=[dict(column="d1", position=1), dict(column="d7", position=7)]),
)


def run(key, f, a, prior, audit, cancelled):
    family, name = key.split("@")[0].split(".")
    if family == "plan":
        from data_kratos.analysis._planning import plan

        return plan(f, a, audit, name, prior, cancelled)
    if family == "time":
        from data_kratos.analysis._forecasting import forecast

        return forecast(f, a, audit, name, cancelled)
    if family == "curve":
        from data_kratos.analysis._curves import curves, cohorts

        return cohorts(f, a, audit) if name == "cohorts" else curves(f, a, audit, name)


TIME = dict(
    last="末值",
    mean="连续均量",
    trend="线性趋势",
    seasonal="季节朴素",
    ses="简单指数平滑",
    holt="Holt",
    damped="阻尼趋势",
    winters="Holt-Winters",
    calendar="日历与滞后回归",
    arima="ARIMA",
    sarima="SARIMA",
    sarimax="SARIMAX",
    prophet="Prophet",
    croston="经典Croston间歇需求",
)
DIAG = dict(moving="移动平均", stl="STL", acf="ACF", pacf="PACF", adf="ADF", kpss="KPSS", ljung="Ljung-Box")
T = dict(
    **BASE,
    date="日期列",
    y="指标列",
    freq="D/MS/ME等",
    cutoff="资料可见截止 ISO，纯日期含当天，带时间（含零时）按该时刻。MS 汇总只用已结束自然月，月初单值可省略聚合",
    published="实际值可见日期列",
    revision="同期间修订记录的身份列",
    status="状态列，只纳入ok",
    group="分组列",
    aggregate="sum 可加、last快照、ratio比率；默认唯一",
    numerator="分子列",
    denominator="分母列",
    period="季节长度",
    n="均量期数或诊断滞后",
    regression="c/ct",
    df="残差自由度调整",
)
for n, t in DIAG.items():
    SPECS[f"time.{n}@1"] = (t, "仅历史诊断", T, dict(date="day", y="qty", freq="D", period=7))
T2 = dict(
    **T,
    horizon="向后步数",
    origins="回测截止数组，日期与时刻口径同 cutoff",
    windows="训练长度数组，0扩展",
    candidates="同窗多法预测数组，回测另需有真值的 origins 或 holdout。" + "/".join(TIME),
    season="add/mul",
    order="ARIMA [p,d,q]",
    seasonal_order="[P,D,Q,s]",
    orders="有限备选[p,d,q]列表，训练内AIC",
    alpha="Croston系数",
    external="外生列到可见日期列映射，日历回归、SARIMAX、Prophet用",
    lags="日历回归正滞后数组",
    level="原生区间水平默认0.95",
    holdout="有序留出末几期，月汇总从最后已结月份倒推",
    future="是否预测当前截止后，默认true",
    interval="heuristic 用留出标准差启发带；empirical 用之前可见的同一步长留出误差分位数，整期单算",
)
for n, t in {**TIME, "compare": "同窗多法预测与回测"}.items():
    SPECS[f"time.{n}@1"] = (
        t,
        "candidates 同窗多法未来预测，默认末值和趋势，一次给逐期、合计与合图。有真值才回测" if n == "compare" else "时间预测与滚动回测",
        T2 if n == "compare" else {k: v for k, v in T2.items() if k != "candidates"},
        dict(date="day", y="qty", freq="D", horizon=7, period=7),
    )

PLAN = dict(
    **BASE,
    id="变量名列，默认行序",
    objective="单位目标列，省略只求可行",
    direction="max 或 min",
    lower="下界列，默认0",
    upper="上界列，默认无限",
    integer="整数标记列 0/1 或统一 true，mip 默认全整数，二元另设上界1",
    constraints="数组，每项 {column:单位耗用列或系数数组,min:下限,max:上限}，相等表示等式",
    time_limit="秒",
)
for n, t in dict(lp="线性规划", mip="整数和混合规划", nonlinear="连续非线性").items():
    fields = PLAN if n != "nonlinear" else dict(**PLAN, A="饱和上限列", B="半饱和列", starts="初值向量数组")
    SPECS[f"plan.{n}@1"] = (
        t,
        "求可行分配或最优" + ("，饱和贡献加线性项，局部解" if n == "nonlinear" else ""),
        fields,
        dict(objective="net", constraints=[dict(column="cost", max=100)]),
    )
SPECS["plan.sensitivity@1"] = (
    "敏感性与反推",
    "相对变化、百分点、盈亏平衡、组合及原份额约束分配",
    dict(
        **BASE,
        id="组名列",
        value="基数列",
        rate="乘数列，如留存率小数",
        changes="数组，每项{group:组值(省略全部),relative:基数相对增量小数,points:乘数增加百分点,rate:替换乘数,cost:总增量成本,margin:单位贡献}",
        grid="参数名到数值数组，取笛卡尔积",
        goal="总体目标",
        bounds="组名到[min,max]变化百分数，按原份额法",
    ),
    dict(value="users", rate="rate", changes=[dict(points=5, cost=4000)]),
)
SPECS["plan.condition@1"] = (
    "同版条件复算",
    "原预测表同成员或日历同起点换排期，不重训",
    dict(
        **BASE,
        changes="原始特征到替换值或完整数组",
        ids="可选对象ID列表",
        origin="日历截止 ISO",
        window="日历训练长度",
        group="日历分组",
    ),
    dict(input="old", changes=dict(u=10)),
)
SPECS["plan.simulate@1"] = (
    "蒙特卡洛",
    "同批冲击配对比较固定方案风险，baseline 指定现状方案名",
    dict(
        BASE,
        chart="true 输出亏损、指定目标未达标及落后基准的频率图和计数分母表。冲击与净值明细用 draw_id 对齐",
        distributions="冲击名到分布。离散为 {kind:discrete,values:取值数组,probabilities:有依据的概率数组}，缺概率仅列非概率情景。其他为 {kind:normal/lognormal/uniform/triangular/beta/binomial/poisson,args:位置参数数组}。省略分布时按同期历史整行重抽",
        independent="多边际明确独立才为true",
        block="经验连续块长度",
        plans="方案名到{base:固定净值,weights:冲击名到单位净贡献}",
        baseline="比较时明确填写现状方案名，省略时以首项为参照。behind 是该行方案低于 compared_to 的次数，ahead 是高于的次数",
        seed="默认42",
        draws="抽样次数",
        target="达标下限",
        nonnegative="非负冲击名数组",
    ),
    dict(
        baseline="current",
        plans=dict(current=dict(weights=dict(sales=2)), other=dict(weights=dict(sales=3))),
    ),
)
SPECS["plan.pareto@1"] = (
    "帕累托",
    "两目标、底线扫描、优先级退让与权重",
    dict(
        **BASE,
        id="方案列",
        objectives="两个列名数组",
        directions="两个max/min",
        feasible="0/1可行列",
        thresholds="第二项目标底线数组",
        tolerance="首项目标允许退让量",
        weights="两权重，按候选极差归一",
        linear="true 时每行为变量，按两目标的单位贡献列求端点和给定底线档位",
        constraints=PLAN["constraints"],
        integer=PLAN["integer"],
        lower=PLAN["lower"],
        upper=PLAN["upper"],
        time_limit=PLAN["time_limit"],
    ),
    dict(objectives=["profit", "risk"], directions=["max", "min"]),
)
for n, t in dict(stochastic="随机规划", robust="鲁棒优化", regret="最小最大后悔值").items():
    SPECS[f"plan.{n}@1"] = (
        t,
        "有限联合情景共同决策，按方案行和情景列；可解线性或整数变量",
        dict(
            **BASE,
            id="方案或变量列",
            scenarios="情景净值列名数组",
            direction="max/min",
            probabilities="可靠情景概率数组",
            feasible="固定方案各情景可行标记列数组",
            threshold="各情景均须满足的底线或上限",
            linear="true时每行一个变量，情景列为单位贡献，按约束求共同解",
            constraints=PLAN["constraints"] + "，可用 scenario 字段限定所属情景",
            integer=PLAN["integer"],
            lower="下界列",
            upper="上界列",
            time_limit="单次秒数",
        ),
        dict(id="plan", scenarios=["low", "high"]),
    )
SPECS["plan.recourse@1"] = (
    "两阶段随机规划",
    "共同首订和一次按信息补货",
    dict(
        **BASE,
        demand="需求列",
        probability="概率列",
        signal="补货时只能看到部分信息才填信号列。已知实际需求时省略，同信号必须同动作",
        cost="首订单位成本",
        extra="补货单位成本",
        capacity="最大补货量",
        price="售价",
        salvage="残值",
        fixed="固定首订量",
        time_limit="单次秒数",
    ),
    dict(demand="d", probability="p", cost=10, extra=12, capacity=80, price=18, salvage=2),
)
