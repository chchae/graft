"""Scientific source digests across integrated CReM output lifecycle changes."""

# The exact source revisions below change export or work database retirement.
# Other source changes keep their own fingerprints.
_EXPORT_ONLY_EQUIVALENTS = {
    # chemistry/combichem3d/output.py
    '77b36880a2997111b74cf4b8d9c6f3523ccabae98d4980e82b88ec823993013a':
        '39e11805f8a389c49a2346a3f032cbd871b3a40eb0d3cfecc47ebe7effc0ecea',
    # stages/combichem_3d.py
    '6399774f7e0ec96ae60ae2a2bd1449f1263c6040c3b7e148882f53ac93e2d245':
        'e6ae03064f52aee1dd2e80b4785ab86875a7c2cb0c7026620109c81a87bda329',
    # stages/combichem_slurm.py
    '14fe43ce73a6592be98ef06950c45661653ec83ba886501ebd0dad3527e337ce':
        'fff52b3ae516504d108b2c3f2dc4aaccdecde6103a3c2f5fbb82cdc918b8cef7',
    # stages/crem_generate.py
    '166c04bc18062d45202da13317fbeab86ccacc64d1219b208c514d78e37be0bb':
        'c4b74030f6be3d5ce770c58c6960a2659c110d7e6e76d8c28e86b01134317b4c',
    # stages/crem_parent_pose.py
    '05e20ab268085b85b4065e1b43113c7a122678d735f18c2022cd4606bb6ef2c8':
        'e8bfde8b0181f498bc188daaa72a6513baa3fd4533c9aa4cbfd74de0f0b3cfb2',
    # crem_generate.py with only the published changes
    'c5cef7e25bf22d921565e3de61a3f931371eed979874d54fbf67bc678ce332d0':
        '80fc429fbdf86e3e339982c4ca0be7157fe500f77dae91e24fad90edf1a7c1d9',
    # combichem_slurm.py with only the published changes
    'a0394bbe211f0cf0fcb7013647e1980239ae502b9a279613ef36af5b917b88b4':
        '7c1e0d52f82c8ba0615771a3875eded8a511396dd90603acbd5eb45b96d2c4e7',
}


def compatible_output_digest(digest):
    return _EXPORT_ONLY_EQUIVALENTS.get(digest, digest)
