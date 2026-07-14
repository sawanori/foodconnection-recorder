'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useLazyQuery } from '@apollo/client';
import { SELECT_DIRECTORY } from '@/lib/graphql/queries';

interface UseDirectorySelectorReturn {
  selectDirectory: () => void;
  isSelecting: boolean;
  error: string | null;
}

/**
 * ディレクトリ選択ダイアログの共通ロジックを提供するカスタムフック。
 * JobForm と ReplicationForm の重複ロジックを統合。
 *
 * @param onSelected - ディレクトリが選択された時に呼ばれるコールバック
 */
export function useDirectorySelector(
  onSelected: (path: string) => void,
): UseDirectorySelectorReturn {
  const [isSelecting, setIsSelecting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // クエリ発行時のカウンターで新しい結果かどうかを判定
  const queryCountRef = useRef(0);
  const lastProcessedCountRef = useRef(0);

  const [execSelectDirectory, { data: dirData, loading: dirLoading, error: dirError }] =
    useLazyQuery(SELECT_DIRECTORY, {
      fetchPolicy: 'network-only',
    });

  // ディレクトリ選択結果を処理
  useEffect(() => {
    if (dirLoading) return;
    if (queryCountRef.current === lastProcessedCountRef.current) return;

    lastProcessedCountRef.current = queryCountRef.current;

    if (dirData?.selectDirectory && isSelecting) {
      onSelected(dirData.selectDirectory);
      setIsSelecting(false);
    } else if (dirData && !dirData.selectDirectory && isSelecting) {
      // キャンセルされた場合
      setIsSelecting(false);
    }
  }, [dirData, dirLoading, isSelecting, onSelected]);

  // エラーハンドリング
  useEffect(() => {
    if (dirError && isSelecting) {
      setIsSelecting(false);
      setError(`フォルダの選択に失敗しました: ${dirError.message}`);
      console.error('Directory selection error:', dirError);
    }
  }, [dirError, isSelecting]);

  const selectDirectory = useCallback(() => {
    setError(null);
    setIsSelecting(true);
    queryCountRef.current += 1;
    execSelectDirectory();
  }, [execSelectDirectory]);

  return { selectDirectory, isSelecting, error };
}
