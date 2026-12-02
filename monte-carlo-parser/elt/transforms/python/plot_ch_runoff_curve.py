import io
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from elt.config.settings import ConfigProtocol, load_config
from elt.transforms.python.runoff_markov import runoff_matrix, scs_lumped


def plot_ch_runoff_curve(config: Optional[ConfigProtocol] = None) -> bytes:
    """Generate the 'Kurva CH-Run off' plot comparing lumped monthly SCS-CN vs Event-Based SCS-CN as PNG bytes."""
    resolved_config: ConfigProtocol = config if config is not None else load_config()

    cn = float(resolved_config.runoff.curve_number)

    pp = np.linspace(0, 450, 226)
    fig, a = plt.subplots(figsize=(7, 5))
    a.plot(
        pp,
        scs_lumped(pp, cn=cn),
        color="gray",
        ls=":",
        label="SCS-CN langsung bulanan (lama)",
    )
    a.plot(
        pp,
        runoff_matrix(pp, cn=cn),
        color="#9467bd",
        lw=2,
        label="SCS-CN berbasis kejadian (baru)",
    )
    a.set_xlabel("Curah hujan bulanan (mm)")
    a.set_ylabel("Run off bulanan (mm)")
    a.set_title(f"Kurva CH-Run off (CN={cn:g})")
    a.grid(alpha=0.3)
    a.legend()
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150)
    plt.close(fig)
    return buf.getvalue()
