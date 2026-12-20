"""Active implementation behind the stable core compatibility APIs.

Call-scoped legacy bindings retain override timing, native I/O and transactions.
Importing this module never initializes a project or starts scientific work.
"""
from __future__ import annotations


def conditions_summary(ph, pht, max_states, max_stereo, **_):
    return f'LigPrep settings: pH {ph} ± {pht}, Epik max states={max_states}, max stereoisomers={max_stereo}.'


def run_ligprep_once(schrodinger, input_file, glide_root, host, ph=7.4, pht=1.0, max_states=2, max_stereo=1, ring_confs=1, cpus=None, compound_ids=None, *, report_conditions=True, _legacy):
    """Run LigPrep once while limiting state expansion for docking."""
    from graft.config import ligprep_job_options
    if compound_ids is None:
        with input_file.open() as stream:
            compound_count = sum((bool(line.strip()) for line in stream))
    else:
        compound_count = len(compound_ids)
    job_options = ligprep_job_options(host, compound_count, cpus)
    output_file = glide_root / 'ligprep.maegz'
    if compound_ids is None and output_file.exists():
        output_file.unlink()
    epik_options = f'-We,-ph,{ph},-pht,{pht},-ms,{max_states}'
    conditions = conditions_summary(ph, pht, max_states, max_stereo) if report_conditions else None
    command = [schrodinger / 'ligprep', '-ismi', input_file, '-omae', output_file, '-epik', epik_options, '-s', str(max_stereo), *job_options]
    if compound_ids is None:
        from graft.ligprep_recovery import input_summary
        if conditions:
            print(conditions, flush=True)
        print(f'LigPrep submitting ({input_summary(command, compound_count)}).', flush=True)
        command.append('-WAIT')  # Retain the standalone synchronous API.
        _legacy.run_command(command, cwd=glide_root)
    else:
        from graft.ligprep_recovery import run_or_recover
        if not run_or_recover(command, glide_root, compound_ids, output_file, conditions=conditions):
            return None
    if not output_file.exists():
        raise RuntimeError('LigPrep output not created.')
    return output_file


def split_ligprep_by_reference(schrodinger, ligprep_file, groups, glide_root, *, _legacy):
    map_file = _legacy.write_reference_map(groups, glide_root)
    splitter = _legacy.create_ligprep_splitter(glide_root)
    (glide_root / 'ligprep_counts.json').unlink(missing_ok=True)
    for reference_id in groups:
        stale = glide_root / f'ref_{reference_id}' / 'ligprep_group.maegz'
        if stale.exists():
            stale.unlink()
    _legacy.run_command([schrodinger / 'run', splitter, ligprep_file, map_file, glide_root], cwd=glide_root)
    group_files = {}
    for reference_id in groups:
        group_file = glide_root / f'ref_{reference_id}' / 'ligprep_group.maegz'
        if group_file.exists() and group_file.stat().st_size > 0:
            group_files[reference_id] = group_file
        else:
            print(f'WARNING: no LigPrep structures for reference id={reference_id}')
    return group_files
