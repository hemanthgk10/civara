"""What a journey is built from. This is what an agency author reads.

    base.py     the class each agency extends, and the state a graph carries
    steps.py    the steps a journey is assembled from
    safety.py   the veto: what we will not do, whatever is suggested

`safety` is why each agency may write its own loop. An agency with no
certification page has no reason to carry an attestation step, and the veto
holds either way. tests/test_safety.py is where that is proved.
"""
