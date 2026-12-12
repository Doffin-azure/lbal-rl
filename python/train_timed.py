import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from run_remote_experiment import ROOT, records


def write_json(path, value):
    temp = path.with_suffix('.pending')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--previous', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=86400)
    parser.add_argument('--eval-interval', type=int, default=3600)
    parser.add_argument('--eval-games', type=int, default=1000)
    parser.add_argument('--stage-games', type=int, default=1000)
    parser.add_argument('--seed-start', type=int, default=130_000_000)
    parser.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if args.seconds < 1 or args.eval_interval < 1 or args.seconds % args.eval_interval:
        parser.error('duration must be a positive multiple of evaluation interval')
    if min(args.eval_games, args.stage_games, args.threads) < 1:
        parser.error('budgets and thread count must be positive')
    previous = args.previous.resolve()
    origin = json.loads((previous / 'summary.json').read_text(encoding='utf-8'))
    if not (previous / 'model_final.zip').is_file():
        raise FileNotFoundError(previous / 'model_final.zip')
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    start = time.time()
    deadline = start + args.seconds
    rounds = args.seconds // args.eval_interval + 1
    plan = dict(started_unix=start, deadline_unix=deadline, seconds=args.seconds,
                eval_interval=args.eval_interval, eval_games=args.eval_games, rounds=rounds,
                stage_games=args.stage_games, seed_start=args.seed_start, threads=args.threads,
                previous=str(previous), commit=commit)
    write_json(out / 'plan.json', plan)
    history, stages = [], []
    current_train = current_eval = None
    process = None
    phase = 'initial evaluation'
    trained = 0
    initial_total = origin['manifest']['previous_training_games'] + origin['training_games']

    def publish(state):
        train_rows = records(current_train / 'training_games.jsonl') if current_train else []
        eval_rows = records(current_eval / 'after_continuation_games.jsonl') if current_eval else []
        completed = sum(row['games'] for row in history) + len(eval_rows)
        latest = history[-1] if history else None
        metric = (f"胜率 {latest['win_rate'] * 100:.2f}% 平均交租 {latest['avg_rents']:.3f}"
                  if latest else '等待首次评估')
        remaining = max(0, deadline - time.time()) / 3600
        message = f"新增训练 {trained + len(train_rows)} 局 {metric} 训练窗口剩余 {remaining:.2f} 小时"
        data = dict(writer='experiment-progress-v1', state=state,
                    phase=f'{phase} {metric}', completed=completed, total=rounds * args.eval_games,
                    active=[{'device': 'CPU', 'task': message}] if state == 'running' else [],
                    message=message, commit=commit, latest_evaluation=latest,
                    new_training_games=trained + len(train_rows), initial_training_games=initial_total,
                    started_unix=start, deadline_unix=deadline, latest_checkpoint=str(previous))
        write_json(out / 'web-progress.json', data)

    def run(command, log_path):
        nonlocal process
        with log_path.open('w', encoding='utf-8') as log:
            process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            while process.poll() is None:
                publish('running')
                time.sleep(5)
            if process.returncode:
                raise RuntimeError(f'Process exited {process.returncode}: {log_path}')

    try:
        for round_index in range(rounds):
            target = start + round_index * args.eval_interval
            while time.time() < target:
                # 不在已临近的边界启动新的训练解释器。
                if target - time.time() < 15:
                    phase = '等待定时评估'
                    publish('running')
                    time.sleep(min(5, target - time.time()))
                    continue
                stage_index = len(stages)
                current_train = out / f'stage-{stage_index:05d}'
                phase = '训练'
                stage_seed = args.seed_start + stage_index * (args.stage_games + 2)
                run([sys.executable, 'python/train_fresh_rules.py', '--previous', str(previous),
                     '--out', str(current_train), '--games', str(args.stage_games),
                     '--train-seed-start', str(stage_seed), '--sampling-seed', str(85 + stage_index),
                     '--torch-threads', str(args.threads), '--limited-item-toggles', '--no-eval',
                     '--deadline-unix', str(target)], out / f'stage-{stage_index:05d}.log')
                summary = json.loads((current_train / 'summary.json').read_text(encoding='utf-8'))
                rows = records(current_train / 'training_games.jsonl')
                if not rows or len(rows) != summary['training_games']:
                    raise ValueError('Training receipt mismatch')
                if [row['seed'] for row in rows] != list(range(stage_seed, stage_seed + len(rows))):
                    raise ValueError('Training seed mismatch')
                if summary['manifest']['previous_training_games'] != initial_total + trained:
                    raise ValueError('Checkpoint lineage mismatch')
                trained += len(rows)
                previous = current_train
                stages.append({'path': str(previous), 'games': len(rows), 'seed_start': stage_seed})
                current_train = None
                write_json(out / 'stages.json', stages)
            phase = f'评估第 {round_index + 1} 轮 共 {rounds} 轮'
            current_eval = out / f'eval-{round_index:02d}'
            run([sys.executable, 'python/manual_evaluate.py', str(previous), '--out', str(current_eval),
                 '--games', str(args.eval_games), '--threads', str(args.threads),
                 '--models', 'after_continuation'], out / f'eval-{round_index:02d}.log')
            result = json.loads((current_eval / 'summary.json').read_text(encoding='utf-8'))['evaluations'][0]
            rows = records(current_eval / 'after_continuation_games.jsonl')
            if len(rows) != args.eval_games or [row['seed'] for row in rows] != list(range(1_900_000_000, 1_900_000_000 + args.eval_games)):
                raise ValueError('Evaluation count or fixed seeds mismatch')
            wins = sum(row['won'] for row in rows)
            mean = sum(row['rents_paid'] for row in rows) / len(rows)
            if result['wins'] != wins or abs(result['avg_rents'] - mean) > 1e-9 or result['truncated_games']:
                raise ValueError('Evaluation receipt mismatch or truncated games')
            history.append(dict(round=round_index, scheduled_unix=target, finished_unix=time.time(),
                                checkpoint=str(previous), cumulative_training_games=initial_total + trained,
                                games=len(rows), wins=wins, win_rate=wins / len(rows), avg_rents=mean))
            current_eval = None
            write_json(out / 'evaluations.json', history)
            publish('running')
        phase = '已完成'
        write_json(out / 'verification.json', dict(exit_code=0, commit=commit, new_training_games=trained,
                   evaluation_rounds=len(history), evaluation_games=sum(row['games'] for row in history),
                   final_checkpoint=str(previous), finished_unix=time.time()))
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
