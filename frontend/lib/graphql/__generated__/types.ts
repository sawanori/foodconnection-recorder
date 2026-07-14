import { gql } from '@apollo/client';
import * as Apollo from '@apollo/client';
export type Maybe<T> = T | null | undefined;
export type InputMaybe<T> = T | null | undefined;
export type Exact<T extends { [key: string]: unknown }> = { [K in keyof T]: T[K] };
export type MakeOptional<T, K extends keyof T> = Omit<T, K> & { [SubKey in K]?: Maybe<T[SubKey]> };
export type MakeMaybe<T, K extends keyof T> = Omit<T, K> & { [SubKey in K]: Maybe<T[SubKey]> };
export type MakeEmpty<T extends { [key: string]: unknown }, K extends keyof T> = { [_ in K]?: never };
export type Incremental<T> = T | { [P in keyof T]?: P extends ' $fragmentName' | '__typename' ? T[P] : never };
const defaultOptions = {} as const;
/** All built-in and custom scalars, mapped to their actual values */
export type Scalars = {
  ID: { input: string; output: string; }
  String: { input: string; output: string; }
  Boolean: { input: boolean; output: boolean; }
  Int: { input: number; output: number; }
  Float: { input: number; output: number; }
  DateTime: { input: string; output: string; }
};

export type CreateJobInput = {
  endPage: Scalars['Int']['input'];
  outputDir: Scalars['String']['input'];
  startPage: Scalars['Int']['input'];
};

export type CreateReplicationJobInput = {
  inputFolder: Scalars['String']['input'];
  model?: InputMaybe<ImageGeneratorModelEnum>;
  outputDir: Scalars['String']['input'];
  sourceUrl?: InputMaybe<Scalars['String']['input']>;
};

export type CreateSingleUrlJobInput = {
  outputDir: Scalars['String']['input'];
  url: Scalars['String']['input'];
};

export enum ImageGeneratorModelEnum {
  Claude = 'CLAUDE',
  Gemini = 'GEMINI'
}

export type Job = {
  __typename?: 'Job';
  createdAt: Scalars['DateTime']['output'];
  endPage?: Maybe<Scalars['Int']['output']>;
  id: Scalars['ID']['output'];
  jobType: Scalars['String']['output'];
  outputDir: Scalars['String']['output'];
  processedItems: Scalars['Int']['output'];
  sourceUrl?: Maybe<Scalars['String']['output']>;
  startPage?: Maybe<Scalars['Int']['output']>;
  status: JobStatusEnum;
  totalItems: Scalars['Int']['output'];
  updatedAt: Scalars['DateTime']['output'];
};

export type JobProgress = {
  __typename?: 'JobProgress';
  currentRecord?: Maybe<Record>;
  jobId: Scalars['ID']['output'];
  processedItems: Scalars['Int']['output'];
  status: JobStatusEnum;
  totalItems: Scalars['Int']['output'];
};

export enum JobStatusEnum {
  Completed = 'COMPLETED',
  Failed = 'FAILED',
  Pending = 'PENDING',
  Running = 'RUNNING'
}

export type Mutation = {
  __typename?: 'Mutation';
  createJob: Job;
  createReplicationJob: ReplicationJob;
  createSingleUrlJob: Job;
  refineWithUrl: ReplicationJob;
  retryRecord: Record;
  startJob: Job;
  startReplication: ReplicationJob;
  stopJob: Job;
};


export type MutationCreateJobArgs = {
  input: CreateJobInput;
};


export type MutationCreateReplicationJobArgs = {
  input: CreateReplicationJobInput;
};


export type MutationCreateSingleUrlJobArgs = {
  input: CreateSingleUrlJobInput;
};


export type MutationRefineWithUrlArgs = {
  id: Scalars['ID']['input'];
};


export type MutationRetryRecordArgs = {
  id: Scalars['ID']['input'];
};


export type MutationStartJobArgs = {
  id: Scalars['ID']['input'];
};


export type MutationStartReplicationArgs = {
  id: Scalars['ID']['input'];
};


export type MutationStopJobArgs = {
  id: Scalars['ID']['input'];
};

export type Query = {
  __typename?: 'Query';
  job?: Maybe<Job>;
  jobs: Array<Job>;
  records: Array<Record>;
  replicationJob?: Maybe<ReplicationJob>;
  replicationJobs: Array<ReplicationJob>;
  selectDirectory?: Maybe<Scalars['String']['output']>;
};


export type QueryJobArgs = {
  id: Scalars['ID']['input'];
};


export type QueryRecordsArgs = {
  jobId: Scalars['ID']['input'];
};


export type QueryReplicationJobArgs = {
  id: Scalars['ID']['input'];
};

export type Record = {
  __typename?: 'Record';
  createdAt: Scalars['DateTime']['output'];
  detailPageUrl: Scalars['String']['output'];
  errorMessage?: Maybe<Scalars['String']['output']>;
  htmlFilename?: Maybe<Scalars['String']['output']>;
  id: Scalars['ID']['output'];
  jobId: Scalars['ID']['output'];
  retryCount: Scalars['Int']['output'];
  screenshotFilename?: Maybe<Scalars['String']['output']>;
  shopName: Scalars['String']['output'];
  shopNameSanitized: Scalars['String']['output'];
  shopUrl?: Maybe<Scalars['String']['output']>;
  status: RecordStatusEnum;
  updatedAt: Scalars['DateTime']['output'];
  videoFilename?: Maybe<Scalars['String']['output']>;
};

export enum RecordStatusEnum {
  Failed = 'FAILED',
  Pending = 'PENDING',
  Processing = 'PROCESSING',
  Skipped = 'SKIPPED',
  Success = 'SUCCESS'
}

export type ReplicationJob = {
  __typename?: 'ReplicationJob';
  createdAt: Scalars['DateTime']['output'];
  cssFilename?: Maybe<Scalars['String']['output']>;
  currentIteration: Scalars['Int']['output'];
  errorMessage?: Maybe<Scalars['String']['output']>;
  htmlFilename?: Maybe<Scalars['String']['output']>;
  id: Scalars['ID']['output'];
  inputFolder: Scalars['String']['output'];
  jsFilename?: Maybe<Scalars['String']['output']>;
  metricsJson?: Maybe<Scalars['String']['output']>;
  modelType?: Maybe<Scalars['String']['output']>;
  outputDir: Scalars['String']['output'];
  similarityScore?: Maybe<Scalars['Float']['output']>;
  sourceUrl?: Maybe<Scalars['String']['output']>;
  status: ReplicationStatusEnum;
  updatedAt: Scalars['DateTime']['output'];
  warnings?: Maybe<Scalars['String']['output']>;
};

export enum ReplicationStatusEnum {
  Completed = 'COMPLETED',
  CompletedWithWarnings = 'COMPLETED_WITH_WARNINGS',
  Failed = 'FAILED',
  Generating = 'GENERATING',
  Pending = 'PENDING',
  Scraping = 'SCRAPING',
  Verifying_1 = 'VERIFYING_1',
  Verifying_2 = 'VERIFYING_2',
  Verifying_3 = 'VERIFYING_3'
}

export type Subscription = {
  __typename?: 'Subscription';
  jobProgress: JobProgress;
  recordUpdate: Record;
};


export type SubscriptionJobProgressArgs = {
  jobId: Scalars['ID']['input'];
};


export type SubscriptionRecordUpdateArgs = {
  jobId: Scalars['ID']['input'];
};

export type CreateJobMutationVariables = Exact<{
  input: CreateJobInput;
}>;


export type CreateJobMutation = { __typename?: 'Mutation', createJob: { __typename?: 'Job', id: string, startPage?: number | null | undefined, endPage?: number | null | undefined, outputDir: string, status: JobStatusEnum } };

export type StartJobMutationVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type StartJobMutation = { __typename?: 'Mutation', startJob: { __typename?: 'Job', id: string, status: JobStatusEnum } };

export type StopJobMutationVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type StopJobMutation = { __typename?: 'Mutation', stopJob: { __typename?: 'Job', id: string, status: JobStatusEnum } };

export type RetryRecordMutationVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type RetryRecordMutation = { __typename?: 'Mutation', retryRecord: { __typename?: 'Record', id: string, status: RecordStatusEnum, errorMessage?: string | null | undefined } };

export type CreateSingleUrlJobMutationVariables = Exact<{
  input: CreateSingleUrlJobInput;
}>;


export type CreateSingleUrlJobMutation = { __typename?: 'Mutation', createSingleUrlJob: { __typename?: 'Job', id: string, jobType: string, sourceUrl?: string | null | undefined, outputDir: string, status: JobStatusEnum } };

export type CreateReplicationJobMutationVariables = Exact<{
  input: CreateReplicationJobInput;
}>;


export type CreateReplicationJobMutation = { __typename?: 'Mutation', createReplicationJob: { __typename?: 'ReplicationJob', id: string, inputFolder: string, sourceUrl?: string | null | undefined, outputDir: string, modelType?: string | null | undefined, status: ReplicationStatusEnum } };

export type StartReplicationMutationVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type StartReplicationMutation = { __typename?: 'Mutation', startReplication: { __typename?: 'ReplicationJob', id: string, status: ReplicationStatusEnum, currentIteration: number } };

export type RefineWithUrlMutationVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type RefineWithUrlMutation = { __typename?: 'Mutation', refineWithUrl: { __typename?: 'ReplicationJob', id: string, status: ReplicationStatusEnum, updatedAt: string } };

export type GetJobsQueryVariables = Exact<{ [key: string]: never; }>;


export type GetJobsQuery = { __typename?: 'Query', jobs: Array<{ __typename?: 'Job', id: string, startPage?: number | null | undefined, endPage?: number | null | undefined, outputDir: string, status: JobStatusEnum, totalItems: number, processedItems: number, createdAt: string }> };

export type GetJobQueryVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type GetJobQuery = { __typename?: 'Query', job?: { __typename?: 'Job', id: string, startPage?: number | null | undefined, endPage?: number | null | undefined, outputDir: string, status: JobStatusEnum, totalItems: number, processedItems: number, createdAt: string, updatedAt: string } | null | undefined };

export type GetRecordsQueryVariables = Exact<{
  jobId: Scalars['ID']['input'];
}>;


export type GetRecordsQuery = { __typename?: 'Query', records: Array<{ __typename?: 'Record', id: string, jobId: string, shopName: string, shopUrl?: string | null | undefined, videoFilename?: string | null | undefined, screenshotFilename?: string | null | undefined, status: RecordStatusEnum, errorMessage?: string | null | undefined, retryCount: number }> };

export type GetReplicationJobsQueryVariables = Exact<{ [key: string]: never; }>;


export type GetReplicationJobsQuery = { __typename?: 'Query', replicationJobs: Array<{ __typename?: 'ReplicationJob', id: string, inputFolder: string, status: ReplicationStatusEnum, currentIteration: number, similarityScore?: number | null | undefined, outputDir: string, htmlFilename?: string | null | undefined, cssFilename?: string | null | undefined, jsFilename?: string | null | undefined, errorMessage?: string | null | undefined, createdAt: string, updatedAt: string }> };

export type GetReplicationJobQueryVariables = Exact<{
  id: Scalars['ID']['input'];
}>;


export type GetReplicationJobQuery = { __typename?: 'Query', replicationJob?: { __typename?: 'ReplicationJob', id: string, inputFolder: string, status: ReplicationStatusEnum, currentIteration: number, similarityScore?: number | null | undefined, metricsJson?: string | null | undefined, outputDir: string, htmlFilename?: string | null | undefined, cssFilename?: string | null | undefined, jsFilename?: string | null | undefined, errorMessage?: string | null | undefined, createdAt: string, updatedAt: string } | null | undefined };

export type SelectDirectoryQueryVariables = Exact<{ [key: string]: never; }>;


export type SelectDirectoryQuery = { __typename?: 'Query', selectDirectory?: string | null | undefined };

export type JobProgressSubscriptionVariables = Exact<{
  jobId: Scalars['ID']['input'];
}>;


export type JobProgressSubscription = { __typename?: 'Subscription', jobProgress: { __typename?: 'JobProgress', jobId: string, status: JobStatusEnum, totalItems: number, processedItems: number, currentRecord?: { __typename?: 'Record', id: string, shopName: string, status: RecordStatusEnum } | null | undefined } };

export type RecordUpdateSubscriptionVariables = Exact<{
  jobId: Scalars['ID']['input'];
}>;


export type RecordUpdateSubscription = { __typename?: 'Subscription', recordUpdate: { __typename?: 'Record', id: string, jobId: string, shopName: string, shopUrl?: string | null | undefined, videoFilename?: string | null | undefined, screenshotFilename?: string | null | undefined, status: RecordStatusEnum, errorMessage?: string | null | undefined, retryCount: number } };


export const CreateJobDocument = gql`
    mutation CreateJob($input: CreateJobInput!) {
  createJob(input: $input) {
    id
    startPage
    endPage
    outputDir
    status
  }
}
    `;
export type CreateJobMutationFn = Apollo.MutationFunction<CreateJobMutation, CreateJobMutationVariables>;

/**
 * __useCreateJobMutation__
 *
 * To run a mutation, you first call `useCreateJobMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useCreateJobMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [createJobMutation, { data, loading, error }] = useCreateJobMutation({
 *   variables: {
 *      input: // value for 'input'
 *   },
 * });
 */
export function useCreateJobMutation(baseOptions?: Apollo.MutationHookOptions<CreateJobMutation, CreateJobMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<CreateJobMutation, CreateJobMutationVariables>(CreateJobDocument, options);
      }
export type CreateJobMutationHookResult = ReturnType<typeof useCreateJobMutation>;
export type CreateJobMutationResult = Apollo.MutationResult<CreateJobMutation>;
export type CreateJobMutationOptions = Apollo.BaseMutationOptions<CreateJobMutation, CreateJobMutationVariables>;
export const StartJobDocument = gql`
    mutation StartJob($id: ID!) {
  startJob(id: $id) {
    id
    status
  }
}
    `;
export type StartJobMutationFn = Apollo.MutationFunction<StartJobMutation, StartJobMutationVariables>;

/**
 * __useStartJobMutation__
 *
 * To run a mutation, you first call `useStartJobMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useStartJobMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [startJobMutation, { data, loading, error }] = useStartJobMutation({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useStartJobMutation(baseOptions?: Apollo.MutationHookOptions<StartJobMutation, StartJobMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<StartJobMutation, StartJobMutationVariables>(StartJobDocument, options);
      }
export type StartJobMutationHookResult = ReturnType<typeof useStartJobMutation>;
export type StartJobMutationResult = Apollo.MutationResult<StartJobMutation>;
export type StartJobMutationOptions = Apollo.BaseMutationOptions<StartJobMutation, StartJobMutationVariables>;
export const StopJobDocument = gql`
    mutation StopJob($id: ID!) {
  stopJob(id: $id) {
    id
    status
  }
}
    `;
export type StopJobMutationFn = Apollo.MutationFunction<StopJobMutation, StopJobMutationVariables>;

/**
 * __useStopJobMutation__
 *
 * To run a mutation, you first call `useStopJobMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useStopJobMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [stopJobMutation, { data, loading, error }] = useStopJobMutation({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useStopJobMutation(baseOptions?: Apollo.MutationHookOptions<StopJobMutation, StopJobMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<StopJobMutation, StopJobMutationVariables>(StopJobDocument, options);
      }
export type StopJobMutationHookResult = ReturnType<typeof useStopJobMutation>;
export type StopJobMutationResult = Apollo.MutationResult<StopJobMutation>;
export type StopJobMutationOptions = Apollo.BaseMutationOptions<StopJobMutation, StopJobMutationVariables>;
export const RetryRecordDocument = gql`
    mutation RetryRecord($id: ID!) {
  retryRecord(id: $id) {
    id
    status
    errorMessage
  }
}
    `;
export type RetryRecordMutationFn = Apollo.MutationFunction<RetryRecordMutation, RetryRecordMutationVariables>;

/**
 * __useRetryRecordMutation__
 *
 * To run a mutation, you first call `useRetryRecordMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useRetryRecordMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [retryRecordMutation, { data, loading, error }] = useRetryRecordMutation({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useRetryRecordMutation(baseOptions?: Apollo.MutationHookOptions<RetryRecordMutation, RetryRecordMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<RetryRecordMutation, RetryRecordMutationVariables>(RetryRecordDocument, options);
      }
export type RetryRecordMutationHookResult = ReturnType<typeof useRetryRecordMutation>;
export type RetryRecordMutationResult = Apollo.MutationResult<RetryRecordMutation>;
export type RetryRecordMutationOptions = Apollo.BaseMutationOptions<RetryRecordMutation, RetryRecordMutationVariables>;
export const CreateSingleUrlJobDocument = gql`
    mutation CreateSingleUrlJob($input: CreateSingleUrlJobInput!) {
  createSingleUrlJob(input: $input) {
    id
    jobType
    sourceUrl
    outputDir
    status
  }
}
    `;
export type CreateSingleUrlJobMutationFn = Apollo.MutationFunction<CreateSingleUrlJobMutation, CreateSingleUrlJobMutationVariables>;

/**
 * __useCreateSingleUrlJobMutation__
 *
 * To run a mutation, you first call `useCreateSingleUrlJobMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useCreateSingleUrlJobMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [createSingleUrlJobMutation, { data, loading, error }] = useCreateSingleUrlJobMutation({
 *   variables: {
 *      input: // value for 'input'
 *   },
 * });
 */
export function useCreateSingleUrlJobMutation(baseOptions?: Apollo.MutationHookOptions<CreateSingleUrlJobMutation, CreateSingleUrlJobMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<CreateSingleUrlJobMutation, CreateSingleUrlJobMutationVariables>(CreateSingleUrlJobDocument, options);
      }
export type CreateSingleUrlJobMutationHookResult = ReturnType<typeof useCreateSingleUrlJobMutation>;
export type CreateSingleUrlJobMutationResult = Apollo.MutationResult<CreateSingleUrlJobMutation>;
export type CreateSingleUrlJobMutationOptions = Apollo.BaseMutationOptions<CreateSingleUrlJobMutation, CreateSingleUrlJobMutationVariables>;
export const CreateReplicationJobDocument = gql`
    mutation CreateReplicationJob($input: CreateReplicationJobInput!) {
  createReplicationJob(input: $input) {
    id
    inputFolder
    sourceUrl
    outputDir
    modelType
    status
  }
}
    `;
export type CreateReplicationJobMutationFn = Apollo.MutationFunction<CreateReplicationJobMutation, CreateReplicationJobMutationVariables>;

/**
 * __useCreateReplicationJobMutation__
 *
 * To run a mutation, you first call `useCreateReplicationJobMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useCreateReplicationJobMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [createReplicationJobMutation, { data, loading, error }] = useCreateReplicationJobMutation({
 *   variables: {
 *      input: // value for 'input'
 *   },
 * });
 */
export function useCreateReplicationJobMutation(baseOptions?: Apollo.MutationHookOptions<CreateReplicationJobMutation, CreateReplicationJobMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<CreateReplicationJobMutation, CreateReplicationJobMutationVariables>(CreateReplicationJobDocument, options);
      }
export type CreateReplicationJobMutationHookResult = ReturnType<typeof useCreateReplicationJobMutation>;
export type CreateReplicationJobMutationResult = Apollo.MutationResult<CreateReplicationJobMutation>;
export type CreateReplicationJobMutationOptions = Apollo.BaseMutationOptions<CreateReplicationJobMutation, CreateReplicationJobMutationVariables>;
export const StartReplicationDocument = gql`
    mutation StartReplication($id: ID!) {
  startReplication(id: $id) {
    id
    status
    currentIteration
  }
}
    `;
export type StartReplicationMutationFn = Apollo.MutationFunction<StartReplicationMutation, StartReplicationMutationVariables>;

/**
 * __useStartReplicationMutation__
 *
 * To run a mutation, you first call `useStartReplicationMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useStartReplicationMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [startReplicationMutation, { data, loading, error }] = useStartReplicationMutation({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useStartReplicationMutation(baseOptions?: Apollo.MutationHookOptions<StartReplicationMutation, StartReplicationMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<StartReplicationMutation, StartReplicationMutationVariables>(StartReplicationDocument, options);
      }
export type StartReplicationMutationHookResult = ReturnType<typeof useStartReplicationMutation>;
export type StartReplicationMutationResult = Apollo.MutationResult<StartReplicationMutation>;
export type StartReplicationMutationOptions = Apollo.BaseMutationOptions<StartReplicationMutation, StartReplicationMutationVariables>;
export const RefineWithUrlDocument = gql`
    mutation RefineWithUrl($id: ID!) {
  refineWithUrl(id: $id) {
    id
    status
    updatedAt
  }
}
    `;
export type RefineWithUrlMutationFn = Apollo.MutationFunction<RefineWithUrlMutation, RefineWithUrlMutationVariables>;

/**
 * __useRefineWithUrlMutation__
 *
 * To run a mutation, you first call `useRefineWithUrlMutation` within a React component and pass it any options that fit your needs.
 * When your component renders, `useRefineWithUrlMutation` returns a tuple that includes:
 * - A mutate function that you can call at any time to execute the mutation
 * - An object with fields that represent the current status of the mutation's execution
 *
 * @param baseOptions options that will be passed into the mutation, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options-2;
 *
 * @example
 * const [refineWithUrlMutation, { data, loading, error }] = useRefineWithUrlMutation({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useRefineWithUrlMutation(baseOptions?: Apollo.MutationHookOptions<RefineWithUrlMutation, RefineWithUrlMutationVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useMutation<RefineWithUrlMutation, RefineWithUrlMutationVariables>(RefineWithUrlDocument, options);
      }
export type RefineWithUrlMutationHookResult = ReturnType<typeof useRefineWithUrlMutation>;
export type RefineWithUrlMutationResult = Apollo.MutationResult<RefineWithUrlMutation>;
export type RefineWithUrlMutationOptions = Apollo.BaseMutationOptions<RefineWithUrlMutation, RefineWithUrlMutationVariables>;
export const GetJobsDocument = gql`
    query GetJobs {
  jobs {
    id
    startPage
    endPage
    outputDir
    status
    totalItems
    processedItems
    createdAt
  }
}
    `;

/**
 * __useGetJobsQuery__
 *
 * To run a query within a React component, call `useGetJobsQuery` and pass it any options that fit your needs.
 * When your component renders, `useGetJobsQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useGetJobsQuery({
 *   variables: {
 *   },
 * });
 */
export function useGetJobsQuery(baseOptions?: Apollo.QueryHookOptions<GetJobsQuery, GetJobsQueryVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<GetJobsQuery, GetJobsQueryVariables>(GetJobsDocument, options);
      }
export function useGetJobsLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<GetJobsQuery, GetJobsQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<GetJobsQuery, GetJobsQueryVariables>(GetJobsDocument, options);
        }
// @ts-ignore
export function useGetJobsSuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<GetJobsQuery, GetJobsQueryVariables>): Apollo.UseSuspenseQueryResult<GetJobsQuery, GetJobsQueryVariables>;
export function useGetJobsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetJobsQuery, GetJobsQueryVariables>): Apollo.UseSuspenseQueryResult<GetJobsQuery | undefined, GetJobsQueryVariables>;
export function useGetJobsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetJobsQuery, GetJobsQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<GetJobsQuery, GetJobsQueryVariables>(GetJobsDocument, options);
        }
export type GetJobsQueryHookResult = ReturnType<typeof useGetJobsQuery>;
export type GetJobsLazyQueryHookResult = ReturnType<typeof useGetJobsLazyQuery>;
export type GetJobsSuspenseQueryHookResult = ReturnType<typeof useGetJobsSuspenseQuery>;
export type GetJobsQueryResult = Apollo.QueryResult<GetJobsQuery, GetJobsQueryVariables>;
export const GetJobDocument = gql`
    query GetJob($id: ID!) {
  job(id: $id) {
    id
    startPage
    endPage
    outputDir
    status
    totalItems
    processedItems
    createdAt
    updatedAt
  }
}
    `;

/**
 * __useGetJobQuery__
 *
 * To run a query within a React component, call `useGetJobQuery` and pass it any options that fit your needs.
 * When your component renders, `useGetJobQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useGetJobQuery({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useGetJobQuery(baseOptions: Apollo.QueryHookOptions<GetJobQuery, GetJobQueryVariables> & ({ variables: GetJobQueryVariables; skip?: boolean; } | { skip: boolean; }) ) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<GetJobQuery, GetJobQueryVariables>(GetJobDocument, options);
      }
export function useGetJobLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<GetJobQuery, GetJobQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<GetJobQuery, GetJobQueryVariables>(GetJobDocument, options);
        }
// @ts-ignore
export function useGetJobSuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<GetJobQuery, GetJobQueryVariables>): Apollo.UseSuspenseQueryResult<GetJobQuery, GetJobQueryVariables>;
export function useGetJobSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetJobQuery, GetJobQueryVariables>): Apollo.UseSuspenseQueryResult<GetJobQuery | undefined, GetJobQueryVariables>;
export function useGetJobSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetJobQuery, GetJobQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<GetJobQuery, GetJobQueryVariables>(GetJobDocument, options);
        }
export type GetJobQueryHookResult = ReturnType<typeof useGetJobQuery>;
export type GetJobLazyQueryHookResult = ReturnType<typeof useGetJobLazyQuery>;
export type GetJobSuspenseQueryHookResult = ReturnType<typeof useGetJobSuspenseQuery>;
export type GetJobQueryResult = Apollo.QueryResult<GetJobQuery, GetJobQueryVariables>;
export const GetRecordsDocument = gql`
    query GetRecords($jobId: ID!) {
  records(jobId: $jobId) {
    id
    jobId
    shopName
    shopUrl
    videoFilename
    screenshotFilename
    status
    errorMessage
    retryCount
  }
}
    `;

/**
 * __useGetRecordsQuery__
 *
 * To run a query within a React component, call `useGetRecordsQuery` and pass it any options that fit your needs.
 * When your component renders, `useGetRecordsQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useGetRecordsQuery({
 *   variables: {
 *      jobId: // value for 'jobId'
 *   },
 * });
 */
export function useGetRecordsQuery(baseOptions: Apollo.QueryHookOptions<GetRecordsQuery, GetRecordsQueryVariables> & ({ variables: GetRecordsQueryVariables; skip?: boolean; } | { skip: boolean; }) ) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<GetRecordsQuery, GetRecordsQueryVariables>(GetRecordsDocument, options);
      }
export function useGetRecordsLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<GetRecordsQuery, GetRecordsQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<GetRecordsQuery, GetRecordsQueryVariables>(GetRecordsDocument, options);
        }
// @ts-ignore
export function useGetRecordsSuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<GetRecordsQuery, GetRecordsQueryVariables>): Apollo.UseSuspenseQueryResult<GetRecordsQuery, GetRecordsQueryVariables>;
export function useGetRecordsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetRecordsQuery, GetRecordsQueryVariables>): Apollo.UseSuspenseQueryResult<GetRecordsQuery | undefined, GetRecordsQueryVariables>;
export function useGetRecordsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetRecordsQuery, GetRecordsQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<GetRecordsQuery, GetRecordsQueryVariables>(GetRecordsDocument, options);
        }
export type GetRecordsQueryHookResult = ReturnType<typeof useGetRecordsQuery>;
export type GetRecordsLazyQueryHookResult = ReturnType<typeof useGetRecordsLazyQuery>;
export type GetRecordsSuspenseQueryHookResult = ReturnType<typeof useGetRecordsSuspenseQuery>;
export type GetRecordsQueryResult = Apollo.QueryResult<GetRecordsQuery, GetRecordsQueryVariables>;
export const GetReplicationJobsDocument = gql`
    query GetReplicationJobs {
  replicationJobs {
    id
    inputFolder
    status
    currentIteration
    similarityScore
    outputDir
    htmlFilename
    cssFilename
    jsFilename
    errorMessage
    createdAt
    updatedAt
  }
}
    `;

/**
 * __useGetReplicationJobsQuery__
 *
 * To run a query within a React component, call `useGetReplicationJobsQuery` and pass it any options that fit your needs.
 * When your component renders, `useGetReplicationJobsQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useGetReplicationJobsQuery({
 *   variables: {
 *   },
 * });
 */
export function useGetReplicationJobsQuery(baseOptions?: Apollo.QueryHookOptions<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>(GetReplicationJobsDocument, options);
      }
export function useGetReplicationJobsLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>(GetReplicationJobsDocument, options);
        }
// @ts-ignore
export function useGetReplicationJobsSuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>): Apollo.UseSuspenseQueryResult<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>;
export function useGetReplicationJobsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>): Apollo.UseSuspenseQueryResult<GetReplicationJobsQuery | undefined, GetReplicationJobsQueryVariables>;
export function useGetReplicationJobsSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>(GetReplicationJobsDocument, options);
        }
export type GetReplicationJobsQueryHookResult = ReturnType<typeof useGetReplicationJobsQuery>;
export type GetReplicationJobsLazyQueryHookResult = ReturnType<typeof useGetReplicationJobsLazyQuery>;
export type GetReplicationJobsSuspenseQueryHookResult = ReturnType<typeof useGetReplicationJobsSuspenseQuery>;
export type GetReplicationJobsQueryResult = Apollo.QueryResult<GetReplicationJobsQuery, GetReplicationJobsQueryVariables>;
export const GetReplicationJobDocument = gql`
    query GetReplicationJob($id: ID!) {
  replicationJob(id: $id) {
    id
    inputFolder
    status
    currentIteration
    similarityScore
    metricsJson
    outputDir
    htmlFilename
    cssFilename
    jsFilename
    errorMessage
    createdAt
    updatedAt
  }
}
    `;

/**
 * __useGetReplicationJobQuery__
 *
 * To run a query within a React component, call `useGetReplicationJobQuery` and pass it any options that fit your needs.
 * When your component renders, `useGetReplicationJobQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useGetReplicationJobQuery({
 *   variables: {
 *      id: // value for 'id'
 *   },
 * });
 */
export function useGetReplicationJobQuery(baseOptions: Apollo.QueryHookOptions<GetReplicationJobQuery, GetReplicationJobQueryVariables> & ({ variables: GetReplicationJobQueryVariables; skip?: boolean; } | { skip: boolean; }) ) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<GetReplicationJobQuery, GetReplicationJobQueryVariables>(GetReplicationJobDocument, options);
      }
export function useGetReplicationJobLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<GetReplicationJobQuery, GetReplicationJobQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<GetReplicationJobQuery, GetReplicationJobQueryVariables>(GetReplicationJobDocument, options);
        }
// @ts-ignore
export function useGetReplicationJobSuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<GetReplicationJobQuery, GetReplicationJobQueryVariables>): Apollo.UseSuspenseQueryResult<GetReplicationJobQuery, GetReplicationJobQueryVariables>;
export function useGetReplicationJobSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetReplicationJobQuery, GetReplicationJobQueryVariables>): Apollo.UseSuspenseQueryResult<GetReplicationJobQuery | undefined, GetReplicationJobQueryVariables>;
export function useGetReplicationJobSuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<GetReplicationJobQuery, GetReplicationJobQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<GetReplicationJobQuery, GetReplicationJobQueryVariables>(GetReplicationJobDocument, options);
        }
export type GetReplicationJobQueryHookResult = ReturnType<typeof useGetReplicationJobQuery>;
export type GetReplicationJobLazyQueryHookResult = ReturnType<typeof useGetReplicationJobLazyQuery>;
export type GetReplicationJobSuspenseQueryHookResult = ReturnType<typeof useGetReplicationJobSuspenseQuery>;
export type GetReplicationJobQueryResult = Apollo.QueryResult<GetReplicationJobQuery, GetReplicationJobQueryVariables>;
export const SelectDirectoryDocument = gql`
    query SelectDirectory {
  selectDirectory
}
    `;

/**
 * __useSelectDirectoryQuery__
 *
 * To run a query within a React component, call `useSelectDirectoryQuery` and pass it any options that fit your needs.
 * When your component renders, `useSelectDirectoryQuery` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the query, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useSelectDirectoryQuery({
 *   variables: {
 *   },
 * });
 */
export function useSelectDirectoryQuery(baseOptions?: Apollo.QueryHookOptions<SelectDirectoryQuery, SelectDirectoryQueryVariables>) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useQuery<SelectDirectoryQuery, SelectDirectoryQueryVariables>(SelectDirectoryDocument, options);
      }
export function useSelectDirectoryLazyQuery(baseOptions?: Apollo.LazyQueryHookOptions<SelectDirectoryQuery, SelectDirectoryQueryVariables>) {
          const options = {...defaultOptions, ...baseOptions}
          return Apollo.useLazyQuery<SelectDirectoryQuery, SelectDirectoryQueryVariables>(SelectDirectoryDocument, options);
        }
// @ts-ignore
export function useSelectDirectorySuspenseQuery(baseOptions?: Apollo.SuspenseQueryHookOptions<SelectDirectoryQuery, SelectDirectoryQueryVariables>): Apollo.UseSuspenseQueryResult<SelectDirectoryQuery, SelectDirectoryQueryVariables>;
export function useSelectDirectorySuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<SelectDirectoryQuery, SelectDirectoryQueryVariables>): Apollo.UseSuspenseQueryResult<SelectDirectoryQuery | undefined, SelectDirectoryQueryVariables>;
export function useSelectDirectorySuspenseQuery(baseOptions?: Apollo.SkipToken | Apollo.SuspenseQueryHookOptions<SelectDirectoryQuery, SelectDirectoryQueryVariables>) {
          const options = baseOptions === Apollo.skipToken ? baseOptions : {...defaultOptions, ...baseOptions}
          return Apollo.useSuspenseQuery<SelectDirectoryQuery, SelectDirectoryQueryVariables>(SelectDirectoryDocument, options);
        }
export type SelectDirectoryQueryHookResult = ReturnType<typeof useSelectDirectoryQuery>;
export type SelectDirectoryLazyQueryHookResult = ReturnType<typeof useSelectDirectoryLazyQuery>;
export type SelectDirectorySuspenseQueryHookResult = ReturnType<typeof useSelectDirectorySuspenseQuery>;
export type SelectDirectoryQueryResult = Apollo.QueryResult<SelectDirectoryQuery, SelectDirectoryQueryVariables>;
export const JobProgressDocument = gql`
    subscription JobProgress($jobId: ID!) {
  jobProgress(jobId: $jobId) {
    jobId
    status
    totalItems
    processedItems
    currentRecord {
      id
      shopName
      status
    }
  }
}
    `;

/**
 * __useJobProgressSubscription__
 *
 * To run a query within a React component, call `useJobProgressSubscription` and pass it any options that fit your needs.
 * When your component renders, `useJobProgressSubscription` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the subscription, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useJobProgressSubscription({
 *   variables: {
 *      jobId: // value for 'jobId'
 *   },
 * });
 */
export function useJobProgressSubscription(baseOptions: Apollo.SubscriptionHookOptions<JobProgressSubscription, JobProgressSubscriptionVariables> & ({ variables: JobProgressSubscriptionVariables; skip?: boolean; } | { skip: boolean; }) ) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useSubscription<JobProgressSubscription, JobProgressSubscriptionVariables>(JobProgressDocument, options);
      }
export type JobProgressSubscriptionHookResult = ReturnType<typeof useJobProgressSubscription>;
export type JobProgressSubscriptionResult = Apollo.SubscriptionResult<JobProgressSubscription>;
export const RecordUpdateDocument = gql`
    subscription RecordUpdate($jobId: ID!) {
  recordUpdate(jobId: $jobId) {
    id
    jobId
    shopName
    shopUrl
    videoFilename
    screenshotFilename
    status
    errorMessage
    retryCount
  }
}
    `;

/**
 * __useRecordUpdateSubscription__
 *
 * To run a query within a React component, call `useRecordUpdateSubscription` and pass it any options that fit your needs.
 * When your component renders, `useRecordUpdateSubscription` returns an object from Apollo Client that contains loading, error, and data properties
 * you can use to render your UI.
 *
 * @param baseOptions options that will be passed into the subscription, supported options are listed on: https://www.apollographql.com/docs/react/api/react-hooks/#options;
 *
 * @example
 * const { data, loading, error } = useRecordUpdateSubscription({
 *   variables: {
 *      jobId: // value for 'jobId'
 *   },
 * });
 */
export function useRecordUpdateSubscription(baseOptions: Apollo.SubscriptionHookOptions<RecordUpdateSubscription, RecordUpdateSubscriptionVariables> & ({ variables: RecordUpdateSubscriptionVariables; skip?: boolean; } | { skip: boolean; }) ) {
        const options = {...defaultOptions, ...baseOptions}
        return Apollo.useSubscription<RecordUpdateSubscription, RecordUpdateSubscriptionVariables>(RecordUpdateDocument, options);
      }
export type RecordUpdateSubscriptionHookResult = ReturnType<typeof useRecordUpdateSubscription>;
export type RecordUpdateSubscriptionResult = Apollo.SubscriptionResult<RecordUpdateSubscription>;