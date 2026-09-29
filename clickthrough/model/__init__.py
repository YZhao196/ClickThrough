"""The model layer: the seams that need a language model, made real.

Design §2.7, §2.8, §3, §6.4. Three components in this system need a model — the
vision policy that runs a traversal, the code-aware reviewer that produces the
correctness key, and the judge layer that answers typed step-level questions —
and until now all three were filled by hand-written stand-ins.

Each one is implemented here against the Claude API, behind the same seam the
stand-in satisfies, so the pipeline is unchanged and the swap is one argument.

**This is an optional extra, like the browser.** Nothing in the package imports
it at module level, the SDK is imported lazily, and the default configuration
still runs the stand-ins with no network and no third-party package. What the
extra buys is a probe that is not told the conventions it is supposed to be
discovering, which is the difference between measuring comprehension and
measuring plumbing.
"""

from .config import ModelConfig, available, explain_unavailable, local_interpreter

__all__ = [
    "ModelConfig",
    "available",
    "explain_unavailable",
    "local_interpreter",
]
