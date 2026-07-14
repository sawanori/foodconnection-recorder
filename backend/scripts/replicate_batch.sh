#!/usr/bin/env bash
# replicate_batch.sh — ゴールデン複数ケースを replicate-site スキルで順次実走し、
# 各実行を決定的 eval CLI（マスク常時＋反ゲーミング）で計測して JSONL に記録する。
#
# 生成（vision→コード）は `claude -p "/replicate-site <folder>"`（Claude Code サブスク推論）。
# Anthropic 従量課金 API は一切呼ばない。評価は replicate_eval.py（Anthropic 非呼出）。
#
# 使い方（プロジェクトルートまたは backend/ から）:
#   backend/scripts/replicate_batch.sh                       # 全8ケース×3回
#   backend/scripts/replicate_batch.sh --runs 1              # 全8ケース×1回
#   backend/scripts/replicate_batch.sh --cases "case_01_kashiwa_chuka case_05_ebisu_sushi" --runs 2
#
# 出力:
#   output/skill_<case>_run<k>/        生成物（index.html/styles.css/script.js/assets）
#   docs/plan/agent-skill/batch_results.jsonl   各実行の masked CFS 実測（1行1JSON）
#
# 注意: このスクリプトは human が素の shell から実行する再現用の成果物。
#   Claude Code セッション内からネストして呼ぶことは想定しない（claude -p の入れ子回避）。
set -euo pipefail

# --- リポジトリ位置解決（scripts/ の2つ上がリポジトリルート） ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${BACKEND_DIR}/.." && pwd)"
PY="${BACKEND_DIR}/venv/bin/python"
GOLDEN_INPUTS="${REPO_ROOT}/docs/eval/golden/inputs"
RESULTS="${REPO_ROOT}/docs/plan/agent-skill/batch_results.jsonl"

RUNS=3
CASES=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --runs) RUNS="$2"; shift 2 ;;
    --cases) CASES="$2"; shift 2 ;;
    -h|--help) grep '^#' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "${CASES}" ]]; then
  CASES="$(cd "${GOLDEN_INPUTS}" && ls -d case_* | tr '\n' ' ')"
fi

if ! command -v claude >/dev/null 2>&1; then
  echo "ERROR: 'claude' CLI が PATH にありません（生成に必要）。" >&2
  exit 3
fi

echo "cases : ${CASES}"
echo "runs  : ${RUNS}"
echo "results-> ${RESULTS}"
: > "${RESULTS}"  # truncate

for case in ${CASES}; do
  folder="${GOLDEN_INPUTS}/${case}"
  target="${folder}/target_screenshot.png"
  source_html="${folder}/source.html"
  if [[ ! -f "${target}" ]]; then
    echo "SKIP ${case}: target_screenshot.png 不在" >&2
    continue
  fi
  src_arg=()
  [[ -f "${source_html}" ]] && src_arg=(--source-html "${source_html}")

  for k in $(seq 1 "${RUNS}"); do
    out="${REPO_ROOT}/output/skill_${case}_run${k}"
    best="${REPO_ROOT}/output/skill_${case}_run${k}_best"
    echo "=== ${case} run ${k} ==="
    rm -rf "${out}" "${best}"

    # --- 生成（スキル実走・Claude Code サブスク推論・Anthropic 従量API非呼出） ---
    #   スキルは output/<name>/（name=入力フォルダのbasename）に書く。実行後に run 別 dir へ退避する。
    rm -rf "${REPO_ROOT}/output/${case}"
    claude -p "/replicate-site ${folder}" || {
      echo "WARN: skill 実走が非ゼロ終了（${case} run ${k}）。eval は生成物有無で判定。" >&2
    }

    # スキル出力（output/<case>/）を run 別 dir へ回収
    if [[ -f "${REPO_ROOT}/output/${case}/index.html" ]]; then
      rm -rf "${out}"; cp -R "${REPO_ROOT}/output/${case}" "${out}"
    fi

    # --- 決定的評価（マスク常時＋反ゲーミング・Anthropic 非呼出） ---
    regions="${out}/_manifest.json"
    if [[ ! -f "${regions}" ]]; then
      echo "{\"case\":\"${case}\",\"run\":${k},\"error\":\"no manifest/output\"}" >> "${RESULTS}"
      continue
    fi
    (cd "${BACKEND_DIR}" && "${PY}" scripts/replicate_eval.py \
      --out "${out}" --target "${target}" --regions "${regions}" \
      "${src_arg[@]}" --json 2>/dev/null) \
      | "${PY}" -c "import sys,json; p=json.load(sys.stdin); ev=p.get('eval') or {}; print(json.dumps({'case':'${case}','run':${k},'cfs':p.get('cfs'),'visual':ev.get('visual_overall'),'text_f1':ev.get('text_f1'),'asset':ev.get('asset_coverage'),'height_ratio':ev.get('height_ratio'),'cheat_suspected':p.get('cheat_suspected'),'placeholders':len(p.get('placeholders') or []),'error':p.get('error')}))" \
      >> "${RESULTS}" || echo "{\"case\":\"${case}\",\"run\":${k},\"error\":\"eval failed\"}" >> "${RESULTS}"
  done
done

echo ""
echo "=== batch 完了。集計: ==="
"${PY}" - "${RESULTS}" <<'PYAGG'
import sys, json, statistics
from collections import defaultdict
rows = defaultdict(list)
with open(sys.argv[1]) as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        rows[r["case"]].append(r)
for case in sorted(rows):
    cfs = [x["cfs"] for x in rows[case] if isinstance(x.get("cfs"), (int, float))]
    if cfs:
        print(f"{case}: median_cfs={statistics.median(cfs):.2f} worst={min(cfs):.2f} n={len(cfs)}")
    else:
        print(f"{case}: 有効CFSなし（{[x.get('error') for x in rows[case]]}）")
PYAGG
