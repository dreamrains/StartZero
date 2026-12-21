"""Estimates and diagnostics over an already aligned, full-rank model matrix."""
import math
import warnings

import numpy as np
from scipy import optimize, sparse, special, stats

from data_kratos.analysis import _highs
from data_kratos.analysis._families import holm


def _effect(value, gradient, covariance):
    out = dict(estimate=float(value), se=None, ci95=None, p=None)
    if covariance is not None:
        variance = float(gradient @ covariance @ gradient)
        if variance > 0 and math.isfinite(variance):
            se = math.sqrt(variance)
            radius = float(stats.norm.ppf(.975))*se
            out.update(se=se, ci95=[float(value-radius), float(value+radius)],
                       p=float(2*stats.norm.sf(abs(value/se))))
    return out


def _exp(x):
    return math.exp(x) if x < 709.78 else None


def _summary(out, beta, cov, labels, contrasts, model, x, y, scale):
    terms = []
    for i, label in enumerate(["截距", *labels]):
        effect = _effect(beta[i], np.eye(len(beta))[i], cov)
        if i and model in ("ols", "factor"):
            factor = x[:, i].std()/y.std()
            effect["standardized"] = float(beta[i]*factor)
            if effect["se"] is not None:
                effect["standardized_se"] = float(effect["se"]*factor)
                effect["standardized_ci95"] = [float(v*factor) for v in effect["ci95"]]
        if model in ("logit", "poisson", "nb2"):
            effect.update(exp_beta=_exp(beta[i]), exp_ci95=[_exp(v) for v in effect["ci95"]] if effect["ci95"] else None)
        terms.append(dict(term=label, **effect))
    holm(terms[1:])
    out.update(coefficients=terms, contrasts=[])
    for spec, matrices in contrasts:
        if spec.get("descriptive"):
            probabilities = [float(special.expit(m[0] @ beta)) for m in matrices]
            out["contrasts"].append(dict(**spec, predicted=probabilities, difference=probabilities[1]-probabilities[0]))
            continue
        means, gradients = [], []
        for m in matrices:
            eta = m @ beta
            if model == "logit":
                predictions = special.expit(eta)
                grad = predictions*(1-predictions)
            elif model in ("poisson", "nb2"):
                predictions = grad = scale*np.exp(eta)
            else:
                predictions = eta
                grad = np.ones(len(m))
            means.append(float(predictions.mean()))
            gradients.append(np.mean(grad[:, None]*m, axis=0))
        effect = _effect(means[1]-means[0], gradients[1]-gradients[0], cov)
        out["contrasts"].append(dict(**spec, predicted=means, difference=effect.pop("estimate"), **effect))
    holm([row for row in out["contrasts"] if not row.get("descriptive")])


def _ols(x, y, out, detail):
    n, p = x.shape
    inverse = np.linalg.pinv(x, rcond=max(n, p)*np.finfo(float).eps)
    beta = inverse @ y
    fitted = x @ beta
    residual = y-fitted
    leverage = np.einsum("ij,ji->i", x, inverse)
    rss = float(residual @ residual)
    r2 = 1-rss/float((y-y.mean()) @ (y-y.mean()))
    out.update(r2=r2, adjusted_r2=1-(1-r2)*(n-1)/(n-p) if n > p else None,
               residual_df=n-p, covariance="HC3 正态近似，非截距系数Holm校正", wald=None,
               max_leverage=float(leverage.max()))
    detail.update(fitted=fitted.tolist(), residual=residual.tolist(), leverage=leverage.tolist())
    if n <= p or np.any(1-leverage <= np.finfo(float).eps*n):
        out["limits"].append("残差自由度不足或存在单位杠杆，HC3和联合检验未知。")
        return beta, None
    if np.linalg.norm(residual) <= np.finfo(float).eps*max(n, p)*np.linalg.norm(y):
        out["limits"].append("拟合残差退化，不能据此确认推断精度。")
        return beta, None
    scaled = residual/(1-leverage)
    cook = scaled**2*leverage/(p*rss/(n-p))
    detail["cook"] = cook.tolist()
    out["max_cook"] = dict(position=int(cook.argmax())+1, value=float(cook.max()))
    cov = (inverse*scaled) @ (inverse*scaled).T
    if np.linalg.matrix_rank(cov[1:, 1:]) == p-1:
        w = float(beta[1:] @ np.linalg.solve(cov[1:, 1:], beta[1:]))
        out["wald"] = dict(chi2=w, df=p-1, p=float(stats.chi2.sf(w, p-1)))
    else:
        out["limits"].append("非截距协方差奇异，整体Wald不可估。")
    return beta, cov


def _separation(x, y):
    signed = x*(2*y[:, None]-1)
    # Any strictly positive margin among nonnegative margins implies at least quasi-separation.
    margins = _highs.solve(optimize.linprog, -signed.sum(axis=0), A_ub=-signed, b_ub=np.zeros(len(x)), bounds=(-1, 1))
    if not margins.success:
        return "分离诊断未收敛"
    if margins.fun < -1e-8:
        strict = _highs.solve(optimize.linprog, np.zeros(x.shape[1]), A_ub=-signed, b_ub=-np.ones(len(x)), bounds=(None, None))
        return "完全分离" if strict.success else "准完全分离"
    return None


def _likelihood(model, x, y, exposure, out, detail):
    from statsmodels.discrete.discrete_model import Logit, NegativeBinomial, Poisson

    n, p = x.shape
    if model == "logit":
        issue = _separation(x, y)
        if issue:
            out["limits"].append(issue+"，不报告无惩罚逻辑回归估计。")
            return None, None
        estimator = Logit(y, x)
        out["estimand"] = "exp_beta为条件OR；对比为同批样本逐行置值后的平均概率差。"
    else:
        estimator = (Poisson(y, x, exposure=exposure) if model == "poisson" else
                     NegativeBinomial(y, x, exposure=exposure, loglike_method="nb2"))
        out["estimand"] = ("log(条件期望次数)=截距+各项贡献+log(暴露量)，偏置系数固定1，斜率取指数为率比。"
                           if exposure is not None else "log(条件期望次数)=截距+各项贡献，斜率取指数为期望次数比。")
    fitted = estimator.fit(disp=False, maxiter=300, method="bfgs" if model == "nb2" else "newton")
    if not fitted.mle_retvals["converged"] or not np.isfinite(fitted.params).all():
        out["limits"].append("最大似然未收敛，参数和推断不可用。")
        return None, None
    out.update(converged=True, covariance="最大似然逆信息矩阵，概率或响应差用Delta正态近似")
    pred = fitted.predict()
    detail.update(fitted=pred.tolist(), residual=(y-pred).tolist())
    if model != "logit":
        alpha = float(fitted.params[-1]) if model == "nb2" else 0.
        if model == "nb2":
            out["alpha"] = alpha
            if alpha <= np.sqrt(np.finfo(float).eps):
                out["limits"].append("NB2离散参数贴近零边界，区间不可靠。")
                return fitted.params[:p], None
        if n > p:
            out["pearson_dispersion"] = float(np.sum((y-pred)**2/(pred+alpha*pred**2))/(n-p))
    try:
        cov = fitted.cov_params()[:p, :p]
        if not np.isfinite(cov).all() or np.linalg.eigvalsh(cov).min() <= 0:
            raise ValueError
    except (ValueError, np.linalg.LinAlgError):
        out["limits"].append("参数协方差不可用，区间及检验未知。")
        cov = None
    return fitted.params[:p], cov


def _quantile(x, y, q, out, detail):
    from statsmodels.regression.quantile_regression import QuantReg

    n, p = x.shape
    identity = sparse.eye(n)
    problem = sparse.hstack([x, identity, -identity], format="csr")
    cost = np.r_[np.zeros(p), np.full(n, q), np.full(n, 1-q)]
    solution = _highs.solve(optimize.linprog, cost, A_eq=problem, b_eq=y, bounds=[(None, None)]*p+[(0, None)]*(2*n))
    if not solution.success:
        out["limits"].append("分位损失最小化未收敛。")
        return None, None
    beta = solution.x[:p]
    residual = y-x @ beta
    detail.update(fitted=(x @ beta).tolist(), residual=residual.tolist())
    out.update(quantile=q, objective=float(solution.fun), at_fit=int(np.isclose(residual, 0).sum()),
               tail_expected=float(min(q, 1-q)*n), covariance="稳健渐近正态，Epanechnikov核，Hall-Sheather带宽")
    # Interior dual weights force zero residuals in every optimum. If they do not
    # identify all slopes, check the range on the optimal face before claiming uniqueness.
    dual = solution.eqlin.marginals
    active = (dual > q-1+1e-9) & (dual < q-1e-9)
    if not active.any() or np.linalg.matrix_rank(x[active]) < p:
        constraints = sparse.vstack([problem, sparse.csr_matrix(cost[None, :])])
        for j in range(p):
            for sign in (1., -1.):
                c = np.zeros_like(cost)
                c[j] = sign
                probe = _highs.solve(optimize.linprog, c, A_eq=constraints, b_eq=np.r_[y, solution.fun],
                                     bounds=[(None, None)]*p+[(0, None)]*(2*n))
                if not probe.success or not np.isclose(probe.x[j], beta[j], rtol=1e-8, atol=1e-8):
                    out["limits"].append("最优解不唯一或唯一性无法确认，仅列一组可行估计，不报区间。")
                    out["nonunique"] = True
                    return beta, None
    if out["tail_expected"] < 1 or n <= p:
        out["limits"].append("尾部有效信息不足，区间未知。")
        return beta, None
    fitted = QuantReg(y, x).fit(q=q, max_iter=3000, p_tol=1e-8, kernel="epa", bandwidth="hsheather")
    cov = fitted.cov_params()
    if (fitted.iterations >= 3000 or not np.isfinite(cov).all() or not np.isfinite(fitted.bandwidth)
            or fitted.bandwidth <= 0 or not np.allclose(fitted.params, beta, atol=1e-4)):
        out["limits"].append("区间算法未稳定复现点值或带宽无效，仅列点估计。")
        return beta, None
    out["bandwidth"] = float(fitted.bandwidth)
    return beta, cov


def fit(a, x, y, labels, exposure, contrasts, derivative):
    import statsmodels

    model = a["model"]
    estimates, details = [], []
    for q in sorted(a["quantiles"]) if model == "quantile" else [None]:
        out = dict(limits=[], quantile=q)
        detail = {}
        estimates.append(out)
        details.append(detail)
        try:
            with warnings.catch_warnings(record=True) as alerts:
                warnings.simplefilter("always")
                if model in ("ols", "factor"):
                    beta, cov = _ols(x, y, out, detail)
                elif model == "quantile":
                    beta, cov = _quantile(x, y, q, out, detail)
                else:
                    beta, cov = _likelihood(model, x, y, exposure, out, detail)
                if beta is not None:
                    _summary(out, beta, cov, labels, contrasts, model, x, y, a.get("rate_scale", 1))
                    if derivative is not None:
                        prob = special.expit(x @ beta)
                        w = prob*(1-prob)
                        slope = derivative @ beta
                        gradient = (w @ derivative + (w*(1-2*prob)*slope) @ x)/len(y)
                        out["average_probability_derivative"] = _effect(np.mean(w*slope), gradient, cov)
            if alerts:
                out["diagnostics"] = sorted({w.category.__name__ for w in alerts})
        except (ValueError, FloatingPointError, OverflowError, np.linalg.LinAlgError, ZeroDivisionError):
            out["limits"].append("数值求解失败，无法支持该项推断。")
    if model == "quantile":
        crossed = [int(i+1) for i, vals in enumerate(zip(*(r.get("fitted", []) for r in details)))
                   if any(a > b+1e-8 for a, b in zip(vals, vals[1:]))]
        return dict(quantiles=estimates, crossings=len(crossed), library=statsmodels.__version__), dict(
            quantiles=details, crossing_positions=crossed)
    return {**estimates[0], "library": statsmodels.__version__}, details[0]

