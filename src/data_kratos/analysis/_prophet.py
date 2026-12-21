"""Run CmdStan in a disposable process, including on cancellation."""

import json
import subprocess
import sys
import os
import tempfile


def project(dates, y, ext, a, cancelled, audit=None):
    payload = json.dumps(
        dict(
            ds=[d.isoformat() for d in dates],
            y=y.tolist(),
            x=ext.to_dict("list"),
            level=a.get("level", 0.95),
            freq=a.get("freq", "D"),
        )
    )
    with tempfile.TemporaryDirectory() as tmp:
        with subprocess.Popen(
            [sys.executable, "-m", "data_kratos.analysis._prophet"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ, PYTHONUTF8="1", MPLCONFIGDIR=tmp, TMP=tmp, TEMP=tmp),
            encoding="utf8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as worker:
            while True:
                try:
                    out, err = worker.communicate(payload, timeout=0.2)
                    count_fit(err, audit)
                    if worker.returncode:
                        raise RuntimeError("Prophet: " + err[-260:])
                    return json.loads(out)
                except subprocess.TimeoutExpired:
                    payload = None
                    if cancelled and cancelled():
                        import psutil

                        try:
                            for child in psutil.Process(worker.pid).children(recursive=True):
                                try:
                                    child.kill()
                                except psutil.NoSuchProcess:
                                    pass
                        finally:
                            worker.kill()
                            _, err = worker.communicate()
                            count_fit(err, audit)
                        raise InterruptedError("Prophet 已取消")


def count_fit(stderr, audit):
    if audit is not None and "Prophet.fit started" in stderr.splitlines():
        audit["fits"] += 1


def fit(d):
    import numpy as np
    import pandas as pd
    import prophet

    np.random.seed(42)
    dates = pd.to_datetime(d["ds"]).tz_localize(None)
    df = pd.DataFrame(dict(ds=dates, **d["x"]))
    n = len(d["y"])
    model = prophet.Prophet(
        interval_width=d["level"],
        daily_seasonality=False,
        weekly_seasonality="auto" if d["freq"] == "D" else False,
    )
    for c in d["x"]:
        model.add_regressor(c)
    train = df.iloc[:n].assign(y=d["y"])
    print("Prophet.fit started", file=sys.stderr, flush=True)
    model.fit(train, seed=42)
    r = model.predict(df.iloc[n:])
    return dict(
        version=prophet.__version__,
        seasonality=model.seasonalities,
        changepoints=model.changepoints.astype(str).tolist(),
        components=r.drop(columns="ds").to_dict("list"),
        prediction=r.yhat.tolist(),
        interval=r[["yhat_lower", "yhat_upper"]].values.tolist(),
    )


if __name__ == "__main__":
    print(json.dumps(fit(json.load(sys.stdin)), default=str, allow_nan=False))
