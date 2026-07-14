import type { CodegenConfig } from '@graphql-codegen/cli';

const config: CodegenConfig = {
  // バックエンドのGraphQLエンドポイント（実行時に必要）
  schema: 'http://localhost:8000/graphql',

  // GraphQLドキュメント（queries, mutations, subscriptions）のパス
  documents: ['lib/graphql/**/*.ts'],

  generates: {
    // 自動生成される型定義ファイル
    'lib/graphql/__generated__/types.ts': {
      plugins: [
        'typescript',
        'typescript-operations',
        'typescript-react-apollo',
      ],
      config: {
        // スキーマの型はすべてexportする
        withHooks: true,
        // コンポーネント生成は不要
        withComponent: false,
        // HOC生成は不要
        withHOC: false,
        // enumをTypeScript enumとして生成
        enumsAsTypes: false,
        // null許容型をMaybeで表現
        maybeValue: 'T | null | undefined',
        // 型名のサフィックス
        typesPrefix: '',
        // スカラー型のマッピング
        scalars: {
          ID: 'string',
          DateTime: 'string',
          JSON: 'Record<string, unknown>',
        },
      },
    },
  },

  // 不要なログを抑制
  silent: false,

  // エラー時に終了コード1を返す
  errorsOnly: false,
};

export default config;
