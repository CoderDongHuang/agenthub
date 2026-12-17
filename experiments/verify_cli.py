"""Run the public CLI against two real Codex tasks in a disposable repository."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from codex_client import Client, find_codex, terminate_tree
from fencelet import Store, process_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex')
    executable = find_codex(parser.parse_args().codex)
    output = ROOT / 'experiments' / 'results' / (time.strftime('%Y%m%d-%H%M%S') + '-cli')
    repository = output / 'repository'
    repository.mkdir(parents=True)
    tasks = []
    summary = {'repository': str(repository), 'checks': {}}

    def git(*arguments):
        return subprocess.run(['git', '-C', str(repository), *arguments], capture_output=True,
                              text=True, encoding='utf-8', check=True).stdout.strip()

    def cli(*arguments, expected=0):
        result = subprocess.run([sys.executable, str(ROOT / 'fencelet.py'), '--repo', str(repository), *arguments],
                                capture_output=True, text=True, encoding='utf-8')
        if result.returncode != expected:
            raise RuntimeError(f'CLI {arguments} exited {result.returncode}: {result.stdout} {result.stderr}')
        return json.loads(result.stdout)

    try:
        git('init', '-b', 'main')
        git('config', 'user.name', 'Fencelet Verification')
        git('config', 'user.email', 'fencelet-verification@localhost')
        original = 'def greeting():\n    return "hello"\n' + '\n# separator\n' * 20 + '\ndef farewell():\n    return "bye"\n'
        (repository / 'demo.py').write_text(original, encoding='utf-8')
        git('add', 'demo.py')
        git('commit', '-m', 'Initial fixture')
        initial_head = git('rev-parse', 'HEAD')
        cli('init')
        for old, new in (('hello', 'hello from task A'), ('bye', 'bye from task B')):
            task = cli('run', '--task', f'Edit only demo.py. Replace exactly the line `    return "{old}"` with `    return "{new}"`. Preserve all other content. Use the file patch tool. Do not seek elevation or commit. The complete current file is supplied below, so shell inspection is optional. Report completion.\n\n{original}',
                       '--timeout', '180', '--codex', executable)
            tasks.append(task)
            print(f'Started {task["id"]}', flush=True)
        store = Store(repository)
        deadline = time.monotonic() + 45
        while True:
            interrupted = store.get(tasks[1]['id'])
            if interrupted['turn_id']:
                break
            if interrupted['status'] not in ('starting', 'running', 'waiting_approval'):
                raise RuntimeError(f'Task ended before crash fixture: {interrupted["status"]}')
            if time.monotonic() >= deadline:
                raise TimeoutError('Task did not start before crash fixture deadline')
            time.sleep(0.2)
        time.sleep(1)
        assert process_token(interrupted['worker_pid']) == interrupted['worker_token']
        terminate_tree(interrupted['worker_pid'])
        recovered_status = cli('status')
        recovered = next(task for task in recovered_status['tasks'] if task['id'] == interrupted['id'])
        assert recovered['status'] == 'lost', recovered
        assert Path(recovered['worktree']).exists()
        cli('stop', interrupted['id'])
        cli('resume', interrupted['id'])
        summary['checks']['worker_crash_detected_and_resumed'] = True
        print('Detected worker crash and resumed original session', flush=True)
        deadline = time.monotonic() + 220
        while True:
            status = cli('status')
            active = [task for task in status['tasks'] if task['status'] in ('starting', 'running', 'waiting_approval')]
            if not active:
                break
            if status['pending_approvals']:
                raise RuntimeError('Fixture unexpectedly requested approval')
            if time.monotonic() >= deadline:
                raise TimeoutError('Codex fixture tasks exceeded verification deadline')
            time.sleep(1)
        summary['tasks'] = status['tasks']
        assert all(task['status'] == 'completed' for task in status['tasks']), status
        assert len({task['thread_path'] for task in status['tasks']}) == 2
        assert store.get(interrupted['id'])['thread_id'] == interrupted['thread_id']
        assert Path(store.get(interrupted['id'])['thread_path']).samefile(interrupted['thread_path'])
        for task in status['tasks']:
            reader = Client(executable, repository, output / ('session-' + task['id']))
            try:
                resumed = reader.call('thread/resume', {'threadId': task['thread_id'], 'path': task['thread_path']})['thread']
                assert Path(resumed['path']).samefile(task['thread_path'])
                restored = reader.call('thread/read', {'threadId': task['thread_id'], 'includeTurns': True})['thread']
                assert Path(restored['cwd']).resolve() == Path(task['worktree']).resolve()
                user_inputs = [item['text'] for turn in restored['turns'] for item in turn['items']
                               if item['type'] == 'userMessage' for item in item['content'] if item['type'] == 'text']
                assert task['prompt'] in user_inputs, restored
            finally:
                reader.close()
        summary['checks']['distinct_sessions_recovered_correctly'] = True
        first, second = (Path(task['worktree']) for task in tasks)
        assert 'hello from task A' in (first / 'demo.py').read_text(encoding='utf-8')
        assert 'bye from task B' in (second / 'demo.py').read_text(encoding='utf-8')
        assert (repository / 'demo.py').read_text(encoding='utf-8') == original
        assert git('rev-parse', 'HEAD') == initial_head
        assert git('status', '--porcelain') == ''
        summary['checks']['source_unchanged'] = True
        (first / 'untracked.txt').write_text('untracked fixture', encoding='utf-8')
        git_first = ['git', '-C', str(first)]
        subprocess.run([*git_first, 'add', 'demo.py'], check=True, capture_output=True)
        index_before = subprocess.run([*git_first, 'ls-files', '--stage'], check=True, capture_output=True).stdout
        shown = cli('show', tasks[0]['id'], '--diff')
        assert set(shown['files']) == {'demo.py', 'untracked.txt'}
        assert 'untracked fixture' in shown['diff']
        summary['checks']['untracked_in_review'] = True
        index_after = subprocess.run([*git_first, 'ls-files', '--stage'], check=True, capture_output=True).stdout
        assert index_after == index_before
        summary['checks']['staged_changes_preserved'] = True
        clean = cli('check', tasks[0]['id'], tasks[1]['id'])
        assert clean['modified_file_overlap']['demo.py'] == [task['id'] for task in tasks]
        assert clean['clean']
        summary['clean_merge'] = clean
        assert git('status', '--porcelain') == ''
        summary['checks']['same_file_disjoint_edits_merge_cleanly'] = True
        second_source = (second / 'demo.py').read_text(encoding='utf-8')
        (second / 'demo.py').write_text(second_source.replace('"hello"', '"conflicting hello"'), encoding='utf-8')
        conflict = cli('check', tasks[0]['id'], tasks[1]['id'], expected=1)
        assert not conflict['clean']
        summary['conflicting_merge'] = conflict
        summary['checks']['actual_conflict_detected'] = True
        denied_cleanup = subprocess.run([sys.executable, str(ROOT / 'fencelet.py'), '--repo', str(repository),
                                         'cleanup', tasks[0]['id']], capture_output=True, text=True)
        assert denied_cleanup.returncode == 1
        assert first.exists()
        summary['checks']['dirty_cleanup_requires_discard'] = True
    except BaseException as error:
        summary['error'] = repr(error)
        summary['traceback'] = traceback.format_exc()
        print(repr(error), flush=True)
    finally:
        for task in tasks:
            try:
                cli('stop', task['id'])
                for _ in range(20):
                    current = cli('status')
                    row = next(item for item in current['tasks'] if item['id'] == task['id'])
                    if row['status'] not in ('starting', 'running', 'waiting_approval'):
                        break
                    time.sleep(0.5)
                cli('cleanup', task['id'], '--discard')
            except BaseException as error:
                summary.setdefault('cleanup_errors', []).append(str(error))
        (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Results saved to {output}', flush=True)
    return 1 if 'error' in summary or summary.get('cleanup_errors') else 0


if __name__ == '__main__':
    raise SystemExit(main())
