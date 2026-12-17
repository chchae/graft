"""Pure console rendering; no workflow state, timing or logging side effects."""

def amber_running_message(iteration, reason, timestamp):
    running=reason.removesuffix(' Amber GBSA screening').replace(' still running',' running')
    return f'[driver  ] iteration {iteration}: amber-gbsa: {running}; {timestamp}.'


def amber_commit_message(run_id, updated):
    return f'Amber {run_id}: DB updated={updated};'


def glide_timeout_message(job_label, seconds, *, compound_count=None):
    count = '' if compound_count is None else f' (compounds={compound_count})'
    return f'Glide {job_label}: {seconds}s timeout{count}; stopping.'
