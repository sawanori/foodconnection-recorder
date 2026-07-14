// NOTE: これらの型は手動で管理されています。
// バックエンド起動後に `npm run codegen` を実行すると、
// lib/graphql/__generated__/types.ts にGraphQLスキーマから自動生成された型が出力されます。
// 将来的にはこのファイルの型を自動生成版に移行する予定です。

export enum JobStatus {
  PENDING = 'PENDING',
  RUNNING = 'RUNNING',
  COMPLETED = 'COMPLETED',
  FAILED = 'FAILED',
}

export enum RecordStatus {
  PENDING = 'PENDING',
  PROCESSING = 'PROCESSING',
  SUCCESS = 'SUCCESS',
  FAILED = 'FAILED',
  SKIPPED = 'SKIPPED',
}

export interface Job {
  id: string;
  startPage: number;
  endPage: number;
  outputDir: string;
  status: JobStatus;
  totalItems: number;
  processedItems: number;
  createdAt: string;
  updatedAt: string;
}

export interface Record {
  id: string;
  jobId: string;
  shopName: string;
  shopNameSanitized: string;
  shopUrl?: string;
  detailPageUrl: string;
  videoFilename?: string;
  screenshotFilename?: string;
  status: RecordStatus;
  errorMessage?: string;
  retryCount: number;
  createdAt: string;
  updatedAt: string;
}

export interface JobProgress {
  jobId: string;
  status: JobStatus;
  totalItems: number;
  processedItems: number;
  currentRecord?: Record;
}

export interface CreateJobInput {
  startPage: number;
  endPage: number;
  outputDir: string;
}

export interface ReplicationJob {
  id: string;
  inputFolder: string;
  status: string;
  currentIteration: number;
  similarityScore?: number | null;
  metricsJson?: string | null;
  outputDir: string;
  htmlFilename?: string | null;
  cssFilename?: string | null;
  jsFilename?: string | null;
  sourceUrl?: string | null;
  errorMessage?: string | null;
  createdAt: string;
  updatedAt: string;
}
