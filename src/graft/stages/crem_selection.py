"""Worker-owned 2D selection; native pools continue to own full pose searches."""
import time

from graft import database
from graft.chemistry.combichem3d import crem_selection as selection
from graft.chemistry.combichem3d.logging_utils import logger


def run_job(db, cfg, job, deadline, *, map_chunks=None):
    try:
        if job['kind'] == 'crem_pool':
            parents, excluded = database.growth_crem_pool_input(db, job['token'])
            logger.info('CReM: all %s parents planned; building balanced unique 2D pool, limit=%s',
                        len(parents), cfg['target-count'] * cfg['crem-selection']['pool_multiplier'])
            candidates = selection.build_pool(parents, excluded, cfg['target-count'], cfg['seed'],
                                              cfg['crem-selection'], deadline, **({'map_chunks':map_chunks} if map_chunks is not None else {}))
            report = database.growth_crem_publish_pool(db, job['token'], candidates)
            logger.info('CReM: frozen 2D pool=%s; parent counts=%s; beginning quota-balanced diverse 3D validation',
                        report['pool_count'], report['parent_counts'])
        elif job['kind'] == 'crem_select':
            if time.time() >= deadline:
                raise TimeoutError('CReM diversity selection deadline reached')
            candidates, anchors = database.growth_crem_selection_input(
                db, job, cfg['crem-selection']['global_anchors'])
            picked = selection.pick_candidates(candidates, anchors, job['count'], cfg['seed'])
            if time.time() >= deadline:
                raise TimeoutError('CReM diversity selection deadline reached')
            database.growth_crem_publish_selection(db, job, picked)
        else:
            raise ValueError('Unknown CReM 2D selection job')
    except TimeoutError:
        database.growth_request_stop(db, 'time_limit')
        logger.info('CReM selection time budget reached; pool/claims retained for restart')
