'use client';

import { useState } from 'react';
import { useQuery, useMutation } from '@apollo/client';
import { GET_REPLICATION_JOB } from '@/lib/graphql/queries';
import { REFINE_WITH_URL } from '@/lib/graphql/mutations';
import { useToast } from '@/hooks/useToast';
import type { ReplicationJob } from '@/types';

interface ReplicationProgressProps {
  jobId: string;
}

interface GetReplicationJobData {
  replicationJob: ReplicationJob | null;
}

// metricsJson の期待構造（バックエンドの EvalResult 相当）。
// パースは常に try/catch 経由で行うため、ここでの型は「あればこの形」という前提に過ぎない。
interface EvalResultLike {
  cfs?: number;
  visual_overall?: number;
  text_f1?: number;
  asset_coverage?: number;
  height_ratio?: number;
}

interface IterationEntryLike {
  stage?: string;
  adopted?: boolean;
  reason?: string;
  eval?: EvalResultLike;
}

interface MetricsJsonLike {
  cfs?: number;
  final?: EvalResultLike;
  iterations?: IterationEntryLike[];
  model_id?: string;
}

/** metricsJson (JSON文字列) を安全にパースする。失敗時・null時は null を返す。 */
function parseMetricsJson(raw: string | null | undefined): MetricsJsonLike | null {
  if (!raw) {
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object') {
      return parsed as MetricsJsonLike;
    }
    return null;
  } catch {
    return null;
  }
}

function formatPercent(value: number | undefined | null): string {
  if (typeof value !== 'number' || Number.isNaN(value)) {
    return '-';
  }
  return `${(value * 100).toFixed(1)}%`;
}

const STATUS_LABELS: Record<string, string> = {
  PENDING: '待機中',
  SCRAPING: 'スクレイピング中',
  GENERATING: 'コード生成中',
  VERIFYING_1: '検証中 (1/3)',
  VERIFYING_2: '検証中 (2/3)',
  VERIFYING_3: '検証中 (3/3)',
  COMPLETED: '完了',
  COMPLETED_WITH_WARNINGS: '完了（一部未達）',
  FAILED: '失敗',
};

const STATUS_COLORS: Record<string, string> = {
  PENDING: 'bg-gray-200',
  SCRAPING: 'bg-blue-500',
  GENERATING: 'bg-purple-500',
  VERIFYING_1: 'bg-yellow-500',
  VERIFYING_2: 'bg-yellow-500',
  VERIFYING_3: 'bg-yellow-500',
  COMPLETED: 'bg-green-500',
  COMPLETED_WITH_WARNINGS: 'bg-amber-500',
  FAILED: 'bg-red-500',
};

// VERIFYING_N ステータスから N (1/2/3) を取り出す
const VERIFYING_STEP: Record<string, number> = {
  VERIFYING_1: 1,
  VERIFYING_2: 2,
  VERIFYING_3: 3,
};

export function ReplicationProgress({ jobId }: ReplicationProgressProps) {
  const [isRefining, setIsRefining] = useState(false);
  const [refineError, setRefineError] = useState<string | null>(null);
  const { showToast } = useToast();

  const [showDetailScores, setShowDetailScores] = useState(false);

  const { data, loading, error } = useQuery<GetReplicationJobData>(GET_REPLICATION_JOB, {
    variables: { id: jobId },
    pollInterval: 2000, // 2秒ごとにポーリング
  });

  const [refineWithUrl] = useMutation(REFINE_WITH_URL);

  const handleBrushUp = async () => {
    if (!confirm('ブラッシュアップには数分かかる場合があります。実行しますか？')) {
      return;
    }
    setIsRefining(true);
    setRefineError(null);
    try {
      await refineWithUrl({ variables: { id: jobId } });
      showToast('ブラッシュアップが完了しました！ファイルが更新されています。', 'success');
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : '不明なエラー';
      setRefineError(errorMessage);
      console.error('Brush up failed:', err);
      showToast(`エラーが発生しました: ${errorMessage}`, 'error');
    } finally {
      setIsRefining(false);
    }
  };

  if (loading && !data) {
    return (
      <div className="bg-white rounded-lg shadow-md p-6">
        <div className="animate-pulse">
          <div className="h-4 bg-gray-200 rounded w-1/4 mb-4"></div>
          <div className="h-8 bg-gray-200 rounded w-full"></div>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-md">
        エラー: {error.message}
      </div>
    );
  }

  const job = data?.replicationJob;
  if (!job) {
    return null;
  }

  const statusLabel = STATUS_LABELS[job.status] || job.status;
  const statusColor = STATUS_COLORS[job.status] || 'bg-gray-200';
  const isCompleted = job.status === 'COMPLETED';
  const isFailed = job.status === 'FAILED';
  // COMPLETED / COMPLETED_WITH_WARNINGS のどちらでもスコア表示・生成ファイル表示を行う
  const isDone = job.status === 'COMPLETED' || job.status === 'COMPLETED_WITH_WARNINGS';
  const verifyingStep = VERIFYING_STEP[job.status];
  const metrics = parseMetricsJson(job.metricsJson);

  // 進捗計算
  const progressSteps = [
    'SCRAPING',
    'GENERATING',
    'VERIFYING_1',
    'VERIFYING_2',
    'VERIFYING_3',
    'COMPLETED',
  ];
  const currentIndex = progressSteps.indexOf(job.status);
  const progress = currentIndex >= 0 ? ((currentIndex + 1) / progressSteps.length) * 100 : 0;

  return (
    <div className="bg-white rounded-lg shadow-md p-6">
      <h2 className="text-xl font-semibold mb-4">複製進捗</h2>

      {/* ステータス表示 */}
      <div className="mb-4">
        <span
          className={`inline-block px-3 py-1 rounded-full text-white text-sm font-medium ${statusColor}`}
        >
          {statusLabel}
        </span>
      </div>

      {/* プログレスバー */}
      {!isCompleted && !isFailed && (
        <div className="mb-4">
          <div className="w-full bg-gray-200 rounded-full h-4">
            <div
              className={`h-4 rounded-full transition-all duration-300 ${statusColor}`}
              style={{ width: `${progress}%` }}
            ></div>
          </div>
          <p className="text-sm text-gray-600 mt-1">
            イテレーション: {job.currentIteration}/3
          </p>
        </div>
      )}

      {/* 検証中: 検証 N/3 ・ 類似度 */}
      {verifyingStep !== undefined && (
        <div className="mb-4">
          <p className="text-sm text-gray-600">
            検証 {verifyingStep}/3
            {job.similarityScore !== null && job.similarityScore !== undefined && (
              <> ・ 類似度 {job.similarityScore.toFixed(1)}%</>
            )}
          </p>
        </div>
      )}

      {/* 完了時の類似度スコア（検証中以外の通常表示） */}
      {verifyingStep === undefined && job.similarityScore !== null && job.similarityScore !== undefined && (
        <div className="mb-4">
          <p className="text-sm text-gray-600">類似度スコア</p>
          <p className="text-3xl font-bold text-blue-600">{job.similarityScore.toFixed(1)}%</p>
        </div>
      )}

      {/* 完了時: 詳細スコア（metricsJson）。パース失敗・null 時は何も表示しない */}
      {isDone && metrics && (
        <div className="mb-4 p-4 bg-gray-50 rounded-md border border-gray-200">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium text-gray-700">CFS（総合類似度）</span>
            <span className="inline-block px-2 py-0.5 rounded-full bg-blue-100 text-blue-800 text-sm font-semibold">
              {typeof metrics.cfs === 'number' ? formatPercent(metrics.cfs) : '-'}
            </span>
          </div>

          <button
            type="button"
            onClick={() => setShowDetailScores((prev) => !prev)}
            className="mt-2 text-xs text-blue-600 hover:underline"
          >
            {showDetailScores ? '詳細スコアを隠す ▲' : '詳細スコアを見る ▼'}
          </button>

          {showDetailScores && (
            <div className="mt-3 space-y-3">
              {metrics.final && (
                <div className="overflow-x-auto">
                  <p className="text-xs font-medium text-gray-500 mb-1">最終スコア内訳</p>
                  <table className="min-w-full text-xs text-left">
                    <thead>
                      <tr className="text-gray-500 border-b border-gray-200">
                        <th className="py-1 pr-3">視覚類似度</th>
                        <th className="py-1 pr-3">テキストF1</th>
                        <th className="py-1 pr-3">アセット被覆率</th>
                        <th className="py-1 pr-3">高さ比</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr className="text-gray-700">
                        <td className="py-1 pr-3">{formatPercent(metrics.final.visual_overall)}</td>
                        <td className="py-1 pr-3">{formatPercent(metrics.final.text_f1)}</td>
                        <td className="py-1 pr-3">{formatPercent(metrics.final.asset_coverage)}</td>
                        <td className="py-1 pr-3">
                          {typeof metrics.final.height_ratio === 'number'
                            ? metrics.final.height_ratio.toFixed(2)
                            : '-'}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              )}

              {Array.isArray(metrics.iterations) && metrics.iterations.length > 0 && (
                <div className="overflow-x-auto">
                  <p className="text-xs font-medium text-gray-500 mb-1">イテレーション履歴</p>
                  <table className="min-w-full text-xs text-left">
                    <thead>
                      <tr className="text-gray-500 border-b border-gray-200">
                        <th className="py-1 pr-3">段階</th>
                        <th className="py-1 pr-3">採否</th>
                        <th className="py-1 pr-3">CFS</th>
                      </tr>
                    </thead>
                    <tbody>
                      {metrics.iterations.map((iteration, index) => (
                        <tr key={index} className="text-gray-700 border-b border-gray-100 last:border-0">
                          <td className="py-1 pr-3">{iteration.stage ?? '-'}</td>
                          <td className="py-1 pr-3">
                            {iteration.adopted === undefined
                              ? '-'
                              : iteration.adopted
                                ? '採用'
                                : '破棄'}
                          </td>
                          <td className="py-1 pr-3">
                            {typeof iteration.eval?.cfs === 'number'
                              ? formatPercent(iteration.eval.cfs)
                              : '-'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* 詳細情報 */}
      <div className="text-sm text-gray-600 space-y-2">
        <p>
          <span className="font-medium">複製元:</span>{' '}
          <a
            href={job.sourceUrl ?? '#'}
            target="_blank"
            rel="noopener noreferrer"
            className="text-blue-500 hover:underline"
          >
            {job.sourceUrl}
          </a>
        </p>
        <p>
          <span className="font-medium">出力フォルダ:</span> {job.outputDir}
        </p>
      </div>

      {/* 完了時の出力ファイル */}
      {isDone && (
        <div className="mt-4 space-y-4">
          <div className="p-4 bg-green-50 rounded-md">
            <h3 className="font-medium text-green-800 mb-2">生成ファイル</h3>
            <ul className="text-sm text-green-700 space-y-1">
              {job.htmlFilename && <li>HTML: {job.htmlFilename}</li>}
              {job.cssFilename && <li>CSS: {job.cssFilename}</li>}
              {job.jsFilename && <li>JS: {job.jsFilename}</li>}
            </ul>
            <p className="text-sm text-green-700 mt-2">
              出力先: output/{job.outputDir}/replicated/
            </p>
          </div>

          {/* ブラッシュアップボタン */}
          <div className="p-4 bg-blue-50 rounded-md border border-blue-200">
            <h3 className="font-medium text-blue-800 mb-2">デザイン品質向上</h3>
            <p className="text-sm text-blue-700 mb-3">
              参照URLの実ページを取得して修正します（処理時間: 約3〜5分）
            </p>
            {isRefining && (
              <div className="mb-3 p-3 bg-yellow-50 border border-yellow-200 rounded-md">
                <div className="flex items-center space-x-2">
                  <div className="animate-spin rounded-full h-4 w-4 border-b-2 border-yellow-600"></div>
                  <span className="text-sm text-yellow-800">
                    処理中... このページを閉じないでください
                  </span>
                </div>
              </div>
            )}
            <button
              onClick={handleBrushUp}
              disabled={isRefining}
              className={`w-full px-4 py-3 rounded-md font-medium transition-colors ${
                isRefining
                  ? 'bg-gray-400 cursor-not-allowed text-white'
                  : 'bg-blue-600 hover:bg-blue-700 text-white'
              }`}
            >
              {isRefining ? '⏳ ブラッシュアップ中...' : '🎨 ブラッシュアップ'}
            </button>
            {refineError && (
              <p className="text-sm text-red-600 mt-2">エラー: {refineError}</p>
            )}
          </div>
        </div>
      )}

      {/* エラー表示 */}
      {isFailed && job.errorMessage && (
        <div className="mt-4 p-4 bg-red-50 rounded-md">
          <h3 className="font-medium text-red-800 mb-2">エラー</h3>
          <p className="text-sm text-red-700">{job.errorMessage}</p>
        </div>
      )}
    </div>
  );
}
