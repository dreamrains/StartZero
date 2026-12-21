"""HiGHS calls from short-lived session workers."""
import sys
import warnings


def solve(solver, *args, **kwargs):
    # On Windows the native pool can fault when successive session threads exit.
    # Limit HiGHS itself, independently of BLAS and without changing its tolerances.
    if sys.platform != "win32":
        return solver(*args, **kwargs)
    kwargs["options"] = {**kwargs.get("options", {}), "threads": 1}
    with warnings.catch_warnings():
        # SciPy forwards the native option, announcing the key or key/value pair.
        warnings.filterwarnings(
            "ignore", r"Unrecognized options detected: \{'threads'(?:: 1)?\}\. "
                      r"These will be passed to HiGHS verbatim\.$",
        )
        return solver(*args, **kwargs)
