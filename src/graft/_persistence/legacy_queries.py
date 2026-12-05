"""SQL retained by legacy callers, using their existing connection lifetimes."""


def _legacy_enable_foreign_keys(cursor):
    """Existing import_reference_poses_to_sqlite query; caller owns connection and transaction."""
    return cursor.execute(
        "PRAGMA foreign_keys = ON",
    )




def _legacy_has_compound_table(cursor):
    """Existing initialize_project_database query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'compound'
                """,
    )


def _legacy_reference_count(cursor):
    """Existing initialize_project_database query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT COUNT(*) FROM compound WHERE iteration = 0",
    )


def _legacy_compound_count(cursor):
    """Existing initialize_project_database query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT COUNT(*) FROM compound",
    )


def _legacy_reference_pose_rows(cursor):
    """Existing get_reference_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT
                    id,
                    name,
                    smiles,
                    docking_score,
                    dG_exp
                FROM compound
                WHERE iteration = 0
                ORDER BY id
                """,
    )


def _legacy_unscored_assignment_rows(cursor, params):
    """Existing assign_reference_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT id, smiles
                FROM compound
                WHERE iteration = %s
                  AND docking_score IS NULL
                ORDER BY id
                """,
        params,
    )


def _legacy_clear_reference_assignment(cursor, params):
    """Existing assign_reference_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        """
                        UPDATE compound
                        SET
                            similar_to = NULL,
                            similarity = NULL,
                            modified_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
        params,
    )


def _legacy_store_reference_assignment(cursor, params):
    """Existing assign_reference_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        """
                    UPDATE compound
                    SET
                        similar_to = %s,
                        similarity = %s,
                        modified_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
        params,
    )


def _legacy_global_elite_rows(cursor, params):
    """Existing select_global_elites query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT
                    id,
                    name,
                    smiles,
                    iteration,
                    docking_score,
                    prime_gbsa_score
                FROM compound
                WHERE iteration > 0
                  AND iteration < %s
                  AND prime_gbsa_score IS NOT NULL
                ORDER BY prime_gbsa_score ASC, docking_score ASC, id ASC
                LIMIT %s
                """,
        params,
    )


def _legacy_reference_training_rows(cursor):
    """Existing select_training_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        '''
                SELECT
                    id,
                    name,
                    smiles,
                    iteration,
                    docking_score
                FROM compound
                WHERE iteration = 0
                ORDER BY id
                ''',
    )


def _legacy_docked_training_count(cursor, params):
    """Existing select_training_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        '''
                    SELECT COUNT(*)
                    FROM compound
                    WHERE iteration = %s
                      AND docking_score IS NOT NULL
                    ''',
        params,
    )


def _legacy_docked_training_rows(cursor, params):
    """Existing select_training_compounds query; caller owns connection and transaction."""
    return cursor.execute(
        '''
                    SELECT
                        id,
                        name,
                        smiles,
                        iteration,
                        docking_score
                    FROM compound
                    WHERE iteration = %s
                      AND docking_score IS NOT NULL
                    ORDER BY docking_score ASC
                    LIMIT %s
                    ''',
        params,
    )


def _legacy_reference_group_rows(cursor, params):
    """Existing get_reference_groups query; caller owns connection and transaction."""
    return cursor.execute(
        '''
                SELECT
                    id,
                    name,
                    smiles,
                    similar_to,
                    similarity
                FROM compound
                WHERE iteration = %s
                  AND docking_score IS NULL
                  AND similar_to IS NOT NULL
                ORDER BY similar_to, id
                ''',
        params,
    )


def _legacy_store_docking_scores(cursor, params):
    """Existing update_scores query; caller owns connection and transaction."""
    return cursor.execute(
        '''
                    UPDATE compound
                    SET
                        docking_score = %s,
                        state = 'docked',
                        failed_stage = NULL,
                        failure_message = NULL,
                        modified_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING id
                    ''',
        params,
    )


def _legacy_docking_top_rows(cursor, params):
    """Existing select_iteration_docking_top query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT
                    id,
                    name,
                    docking_score
                FROM compound
                WHERE iteration = %s
                  AND docking_score IS NOT NULL
                ORDER BY docking_score ASC, id ASC
                LIMIT %s
                """,
        params,
    )


def _legacy_store_prime_scores(cursor, params):
    """Existing update_prime_gbsa_scores query; caller owns connection and transaction."""
    return cursor.executemany(
        """
                UPDATE compound
                SET
                    prime_gbsa_score = %s,
                    state = 'prime_gbsa_done',
                    failed_stage = NULL,
                    failure_message = NULL,
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s AND iteration >= 0 AND prime_gbsa_score IS NULL
                """,
        params,
    )


def _legacy_prime_reference_rows(cursor):
    """Existing _prime_reference_rows query; caller owns connection and transaction."""
    return cursor.execute(
        'SELECT id,name,docking_score FROM compound WHERE iteration=0 ORDER BY id',
    )


def _legacy_existing_prime_ids(cursor, params, *, placeholders):
    """Existing _prime_scored_ids query; caller owns connection and transaction."""
    return cursor.execute(
        f"SELECT id FROM compound WHERE id IN ({placeholders}) AND prime_gbsa_score IS NOT NULL",
        params,
    )


def _legacy_prime_elite_rows(cursor, params):
    """Existing _prime_elite_rows query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT
                    id,
                    name,
                    docking_score,
                    prime_gbsa_score
                FROM compound
                WHERE iteration = %s
                  AND prime_gbsa_score IS NOT NULL
                ORDER BY prime_gbsa_score ASC, id ASC
                LIMIT %s
                """,
        params,
    )


def _legacy_iteration_statistics(cursor, params):
    """Existing print_iteration_statistics query; caller owns connection and transaction."""
    return cursor.execute(
        """
                SELECT
                    COUNT(*),
                    COUNT(docking_score),
                    COUNT(prime_gbsa_score),
                    MIN(docking_score),
                    AVG(docking_score),
                    MAX(docking_score),
                    MIN(prime_gbsa_score),
                    AVG(prime_gbsa_score),
                    MAX(prime_gbsa_score),
                    MIN(similarity),
                    AVG(similarity),
                    MAX(similarity)
                FROM compound
                WHERE iteration = %s
                """,
        params,
    )


def _legacy_latest_iteration(cursor):
    """Existing choose_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT COALESCE(MAX(iteration),0) FROM compound",
    )


def _legacy_iteration_population_count(cursor, params):
    """Existing choose_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT COUNT(*) FROM compound WHERE iteration=?",
        params,
    )




def _legacy_prime_eligible_iterations(cursor):
    """Existing eligible_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT DISTINCT iteration FROM compound "
                "WHERE iteration=0 OR (iteration>0 AND docking_score IS NOT NULL) ORDER BY iteration",
    )




def _legacy_prime_retryable_claim_ids(cursor, params, *, pending):
    """Existing _run_stage query; caller owns connection and transaction."""
    return cursor.execute(
        f"SELECT id FROM compound WHERE id IN ({','.join('?' for _ in pending)}) "
                "AND prime_gbsa_score IS NULL AND state=?",
        params,
    )


def _legacy_ligprep_state_rows(cursor, params):
    """Existing _run_stage query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT id,state FROM compound WHERE iteration=?",
        params,
    )


def _legacy_docked_ids(cursor, params):
    """Existing process_completed_job query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT id FROM compound WHERE iteration=? AND docking_score IS NOT NULL",
        params,
    )


def _legacy_synthetic_pending_iteration(cursor, params):
    """Existing choose_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        """
            SELECT MIN(iteration)
            FROM compound
            WHERE iteration>0
              AND (sa_score IS NULL OR (
                  synthetic_feasibility IS NULL AND state IN (?, ?)
              ))
            """,
        params,
    )


def _legacy_synthetic_candidate_rows(cursor, params):
    """Existing process_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        """
            SELECT id, smiles
            FROM compound
            WHERE iteration=? AND synthetic_feasibility IS NULL
              AND state IN (?, ?)
            ORDER BY id
            """,
        params,
    )


def _legacy_store_synthetic_result(cursor, params):
    """Existing process_iteration query; caller owns connection and transaction."""
    return cursor.execute(
        """
                    UPDATE compound
                    SET synthetic_feasibility=?, state=?,
                        failed_stage=NULL, failure_message=NULL,
                        modified_at=CURRENT_TIMESTAMP
                    WHERE id=? AND state=?
                      AND synthetic_feasibility IS NULL
                    """,
        params,
    )


def _legacy_iteration_molecule_rows(cursor, params):
    """Existing import_results query; caller owns connection and transaction."""
    return cursor.execute(
        "SELECT id, smiles FROM compound WHERE iteration=? ORDER BY id",
        params,
    )
