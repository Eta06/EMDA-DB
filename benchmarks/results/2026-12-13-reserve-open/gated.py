"""Check the final build's two verification modes on the same stores."""

import lab
import direct_lab

for module, arm in [(lab, "A"), (direct_lab, "B"), (lab, "C"), (direct_lab, "D")]:
    module.PROBE = module.HERE / "final"
    inline = arm in "CD"
    module.invoke("inline" if inline else "plain", "read-base", arm=arm, trial=0,
                  block=4 if inline else None, cache=0 if inline else None)
