"""Integration checks use a local database, never real platform APIs."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from radar_core.storage import workspace as workspace_module
from radar_core.storage.workspace import DatabaseWorkspace
from tests import database as fixtures
from tests.test_twitch_tracking_storage import tracking_state
from tests.test_steam_twitch_pipeline import mapping_state
from tests.test_twitch_steam_discovery_pipeline import discovery_state

PLATFORM = 'twitch'
ROOT = Path(__file__).resolve().parents[1]


def test_publish_retry_preserves_concurrent_frontend_changes(production, tmp_path, monkeypatch, capsys):
    from radar_backend.jobs import publish_twitch

    snapshot = tmp_path/f'{PLATFORM}_live.json'
    registry = tracking_state(at="2026-09-28T16:30:00Z")
    concurrent_registry = tracking_state("2", at="2026-09-28T16:31:00Z")
    mapping = mapping_state(at="2026-09-28T16:30:00Z")
    concurrent_mapping = mapping_state("101", at="2026-09-28T16:31:00Z", game_id="2")
    discovery = discovery_state(at="2026-09-28T16:30:00Z")
    concurrent_discovery = discovery_state("2", at="2026-09-28T16:31:00Z", appid="101")
    snapshot.write_text(json.dumps({
        "schema_version": 2, "generated_at": "2026-09-28T16:30:00Z", "collection_started_at": "2026-09-28T16:29:00Z",
        "min_viewers": 7000, "coverage": {"collection_complete": True, "stop_reason": "category_directory_exhausted"},
        "candidate_games": [], "top_games": [], "tracking_state": registry, "steam_mapping_state": mapping,
        "steam_discovery_state": discovery,
    }))

    class Raced(DatabaseWorkspace):
        """Another collector commits between this job's read and its commit."""
        raced = False

        def stage_commit(self, paths, message):
            if not Raced.raced:
                Raced.raced = True
                fixtures.commit(production, {
                    fixtures.CATALOG: {"version": 2}, 'data/other-live.json': {"keep": True},
                    'data/twitch_tracking.json': concurrent_registry,
                    'data/twitch_steam_mapping.json': concurrent_mapping,
                    'data/twitch_steam_discovery.json': concurrent_discovery,
                })
            return super().stage_commit(paths, message)

    monkeypatch.setattr(workspace_module, "DatabaseWorkspace", Raced)
    monkeypatch.setattr(sys, 'argv', ['publish', str(snapshot)])
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    for name in ('FRONTEND_REPO_TOKEN', 'RADAR_DATABASE_PRIMARY'):
        monkeypatch.delenv(name, raising=False)
    publish_twitch.main()
    output = capsys.readouterr().out
    assert 'attempt 2 succeeded on the latest snapshot' in output
    saved = lambda path: fixtures.stored_json(production, path)  # noqa: E731
    assert saved(fixtures.CATALOG) == {"version": 2}
    assert saved('data/other-live.json') == {"keep": True}
    assert saved(f'data/{PLATFORM}_live.json')['top_games'] == []
    assert fixtures.last_change(production) == {
        'data/twitch_live.json', 'data/twitch_tracking.json',
        'data/twitch_steam_mapping.json', 'data/twitch_steam_discovery.json'}
    history = 'data/twitch_history/2026-09-29.json'
    # The first attempt already wrote the views; the retry found nothing left to write.
    assert fixtures.head(production, fixtures.VIEWS)['generation'] == 2
    assert {history, 'data/twitch_history_close/2026-09-29.json'} <= fixtures.last_change(production, fixtures.VIEWS)
    assert len(fixtures.stored_json(production, history, fixtures.VIEWS)['hours']) == 1
    saved_registry = saved('data/twitch_tracking.json')
    assert set(saved_registry['games']) == {'1', '2'}
    assert saved_registry['updated_at'] == concurrent_registry['updated_at']
    saved_mapping = saved('data/twitch_steam_mapping.json')
    assert set(saved_mapping['games']) == {'100', '101'}
    assert saved_mapping['updated_at'] == concurrent_mapping['updated_at']
    saved_latest = saved('data/twitch_live.json')
    assert not {'tracking_state', 'steam_mapping_state'}.intersection(saved_latest)
    saved_discovery = saved('data/twitch_steam_discovery.json')
    assert set(saved_discovery['games']) == {'1', '2'}
    assert saved_discovery['updated_at'] == concurrent_discovery['updated_at']
    assert saved_latest['steam_discovery_state'] == saved_discovery
    publication = json.loads((tmp_path/'twitch_publication.json').read_text())
    assert publication['published_revision'] == fixtures.head(production)['manifest_digest']
    assert f"Published Twitch snapshot to the database at {publication['published_revision']}." in output
    assert publication['attempts'] == 2
    assert publication['input_kind'] == 'legacy_collected_snapshot'
    assert publication['job_result']['successful'] is True


def test_publish_script_hands_the_absolute_snapshot_path_to_the_job(tmp_path):
    """The historical command only resolves the path and runs the job from the repository root."""
    binary = tmp_path/'bin'
    binary.mkdir()
    (binary/'python').write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$PWD" "$@"\n')
    (binary/'python').chmod(0o755)
    work = tmp_path/'elsewhere'
    (work/'output').mkdir(parents=True)
    (work/'output/twitch_live.json').write_text('{}')
    env = {key: value for key, value in os.environ.items() if key != 'FRONTEND_REPO_TOKEN'}
    env['PATH'] = str(binary) + os.pathsep + env['PATH']
    for arguments in ([], ['output/twitch_live.json']):
        result = subprocess.run(['bash', str(ROOT/'scripts/publish_frontend.sh'), *arguments], cwd=work,
                                env=env, capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            str(ROOT), '-m', 'radar_backend.jobs.publish_twitch', str((work/'output/twitch_live.json').resolve())]


def test_publishing_without_database_credentials_stops_without_a_receipt(tmp_path):
    snapshot = tmp_path/'twitch_live.json'
    snapshot.write_text(json.dumps({
        "schema_version": 2, "generated_at": "2026-09-28T16:30:00Z", "collection_started_at": "2026-09-28T16:29:00Z",
        "min_viewers": 7000, "coverage": {"collection_complete": True, "stop_reason": "category_directory_exhausted"},
        "candidate_games": [], "top_games": [], "tracking_state": tracking_state(at="2026-09-28T16:30:00Z"),
    }))
    env = {key: value for key, value in os.environ.items()
           if key not in {'TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN', 'FRONTEND_REPO_TOKEN'}}
    # The script runs "python": the interpreter running these tests, wherever it is installed.
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env['PATH']
    result = subprocess.run(['bash', str(ROOT/'scripts/publish_frontend.sh'), str(snapshot)],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'Twitch publication failed (StorageError INVALID_CONFIG); collected JSON remains unchanged.' in result.stderr
    assert 'Traceback' not in result.stderr
    assert not (tmp_path/'twitch_publication.json').exists()


def test_cli_rejects_missing_platform_credentials_before_collection(monkeypatch):
    import importlib
    module = importlib.import_module(f'scripts.update_{PLATFORM}')
    for key in ('YOUTUBE_API_KEY','TWITCH_CLIENT_ID','TWITCH_CLIENT_SECRET','STEAM_API_KEY','FRONTEND_REPO_TOKEN'):
        monkeypatch.delenv(key,raising=False)
    monkeypatch.setattr(sys,'argv',['collector'])
    monkeypatch.setattr(module,f'collect_{PLATFORM}',lambda **kwargs: pytest.fail('Must not call API'))
    with pytest.raises(SystemExit,match='required'):
        module.main()


def test_production_cli_requires_registry_before_api_calls(monkeypatch):
    from scripts import update_twitch

    monkeypatch.setenv('TWITCH_CLIENT_ID', 'fixture-client')
    monkeypatch.setenv('TWITCH_CLIENT_SECRET', 'fixture-secret')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['collector'])
    monkeypatch.setattr(update_twitch, 'collect_twitch', lambda **kwargs: pytest.fail('Must not call API'))
    with pytest.raises(SystemExit, match='tracking-state'):
        update_twitch.main()


def test_cli_passes_persisted_registry_to_collector(tmp_path, monkeypatch):
    from scripts import update_twitch

    state = tracking_state()
    path = tmp_path / 'state.json'
    path.write_text(json.dumps(state))
    monkeypatch.setenv('TWITCH_CLIENT_ID', 'fixture-client')
    monkeypatch.setenv('TWITCH_CLIENT_SECRET', 'fixture-secret')
    # This fixture exercises the local diagnostic CLI, even when pytest itself
    # runs inside GitHub Actions. Production requirements are tested below.
    monkeypatch.delenv('GITHUB_RUN_ID', raising=False)
    monkeypatch.setattr(sys, 'argv', ['collector', '--tracking-state', str(path)])

    def stop_after_validation(**kwargs):
        from scripts.load_twitch_tracking import validate_persisted_tracking
        assert kwargs['tracking_state'] == validate_persisted_tracking(state)
        raise RuntimeError('collector received persisted enrollments')

    monkeypatch.setattr(update_twitch, 'collect_twitch', stop_after_validation)
    with pytest.raises(RuntimeError, match='persisted enrollments'):
        update_twitch.main()


def test_production_cli_requires_steam_bundle_before_api_calls(tmp_path, monkeypatch):
    from scripts import update_twitch

    path = tmp_path / 'tracking.json'
    path.write_text(json.dumps(tracking_state()))
    monkeypatch.setenv('TWITCH_CLIENT_ID', 'fixture-client')
    monkeypatch.setenv('TWITCH_CLIENT_SECRET', 'fixture-secret')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['collector', '--tracking-state', str(path)])
    monkeypatch.setattr(update_twitch, 'collect_twitch', lambda **kwargs: pytest.fail('Must not call API'))
    with pytest.raises(SystemExit, match='steam-catalog and --steam-mapping'):
        update_twitch.main()


def test_cli_passes_validated_steam_catalog_and_id_mapping(tmp_path, monkeypatch):
    from scripts import update_twitch
    from tests.test_steam_twitch_pipeline import mapping_state, steam_catalog

    state, catalog, mapping = tracking_state(), steam_catalog(), mapping_state()
    discovery = {"schema_version": 1, "updated_at": None, "games": {}}
    paths = {}
    for name, data in [('tracking', state), ('catalog', catalog), ('mapping', mapping), ('discovery', discovery)]:
        paths[name] = tmp_path / f'{name}.json'
        paths[name].write_text(json.dumps(data))
    monkeypatch.setenv('TWITCH_CLIENT_ID', 'fixture-client')
    monkeypatch.setenv('TWITCH_CLIENT_SECRET', 'fixture-secret')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setattr(sys, 'argv', ['collector', '--tracking-state', str(paths['tracking']),
                                    '--steam-catalog', str(paths['catalog']), '--steam-mapping', str(paths['mapping']),
                                    '--steam-discovery', str(paths['discovery'])])
    def collect(**kwargs):
        assert kwargs['steam_catalog'] == catalog
        assert kwargs['steam_mapping_state'] == mapping
        assert kwargs['steam_discovery_state'] == discovery
        raise RuntimeError('validated dual inputs delivered')
    monkeypatch.setattr(update_twitch, 'collect_twitch', collect)
    with pytest.raises(RuntimeError, match='validated dual inputs delivered'):
        update_twitch.main()
