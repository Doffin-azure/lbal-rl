import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def records(path):
    if not path.exists():
        return []
    # 写入中的最后一行须等到完整换行后再计数。
    lines = path.read_bytes().splitlines(keepends=True)
    return [json.loads(line) for line in lines if line.endswith(b'\n')]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--games', type=int, default=1000)
    parser.add_argument('--eval-games', type=int, default=100)
    parser.add_argument('--seed-start', type=int, default=120_000_000)
    parser.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if args.games < 2 or args.eval_games < 1:
        parser.error('Invalid game budget')
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    train, evaluation = out / 'train', out / 'evaluation'
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    started = time.time()
    total = args.games + 2 * args.eval_games
    phase = 'training'
    process = None

    def publish(state):
        rows = records(train / 'training_games.jsonl')
        before = records(evaluation / 'random_initial_games.jsonl')
        after = records(evaluation / 'after_continuation_games.jsonl')
        done = len(rows) + len(before) + len(after)
        if done > total:
            raise ValueError('Game count exceeds budget')
        elapsed = time.time() - started
        wins = sum(bool(row.get('won')) for row in rows)
        mean_rents = sum(row.get('rents_paid', 0) for row in rows) / len(rows) if rows else 0
        before_wins = sum(bool(row.get('won')) for row in before)
        after_wins = sum(bool(row.get('won')) for row in after)
        payload = dict(writer='experiment-progress-v1', state=state, phase=phase,
                       completed=done, total=total, commit=commit,
                       active=[{'device': 'CPU', 'task': phase}] if state == 'running' else [],
                       message=f'Train {len(rows)}/{args.games}, wins {wins}, mean rents {mean_rents:.2f}; baseline {before_wins}/{len(before)} wins; trained {after_wins}/{len(after)} wins',
                       elapsed_seconds=elapsed,
                       train_games=len(rows), train_wins=wins)
        temp = out / 'web-progress.pending'
        temp.write_text(json.dumps(payload), encoding='utf-8')
        os.replace(temp, out / 'web-progress.json')
        return rows, before, after

    commands = [
        ('training', [sys.executable, 'python/train_fresh_rules.py', '--out', str(train),
                      '--games', str(args.games), '--train-seed-start', str(args.seed_start),
                      '--torch-threads', str(args.threads), '--limited-item-toggles', '--no-eval']),
        ('evaluation', [sys.executable, 'python/manual_evaluate.py', str(train), '--out', str(evaluation),
                        '--games', str(args.eval_games), '--threads', str(args.threads),
                        '--models', 'random_initial', 'after_continuation']),
    ]
    try:
        for phase, command in commands:
            publish('running')
            with (out / f'{phase}.log').open('w', encoding='utf-8') as log:
                process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
                while process.poll() is None:
                    publish('running')
                    time.sleep(5)
                if process.returncode:
                    raise RuntimeError(f'{phase} exited {process.returncode}; see {log.name}')
        phase = 'verification'
        rows, before, after = publish('verifying')
        summary = json.loads((train / 'summary.json').read_text(encoding='utf-8'))
        if len(rows) != args.games or summary['training_games'] != len(rows):
            raise ValueError('Training receipt mismatch')
        seeds = [row['seed'] for row in rows]
        if len(set(seeds)) != args.games:
            raise ValueError('Duplicate training seeds')
        for evaluated in (before, after):
            if len(evaluated) != args.eval_games or set(seeds) & {row['seed'] for row in evaluated}:
                raise ValueError('Evaluation count or seed separation mismatch')
        if [row['seed'] for row in before] != [row['seed'] for row in after]:
            raise ValueError('Evaluation seeds differ')
        receipt = {'commit': commit, 'training_games': len(rows), 'evaluation_games_per_model': len(after),
                   'independent_seeds': True, 'exit_code': 0,
                   'elapsed_seconds': time.time() - started}
        (out / 'verification.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
        phase = 'complete'
        publish('finished')
    except BaseException:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        publish('failed')
        raise


if __name__ == '__main__':
    main()
