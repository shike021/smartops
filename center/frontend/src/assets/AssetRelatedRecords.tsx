import { useEffect, useMemo, useState } from 'react';
import { Alert, Empty, Table, Tag, Typography } from 'antd';
import { formatChinaTime } from '../time';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type RelatedCollectionJob = {
  job_id: string;
  name: string;
  asset_ids: string[];
};

export type RelatedCollectionRun = {
  run_id: string;
  job_id: string;
  status: string;
  trigger_source: string;
  started_at?: string | null;
  ended_at?: string | null;
};

export type RelatedIncident = {
  incident_id: string;
  title: string;
  severity: string;
  status: string;
  asset_ids: string[];
};

export type RelatedApproval = {
  approval_request_id: string;
  incident_id: string;
  playbook_id?: string | null;
  capability_id?: string | null;
  status: string;
};

export type RelatedActionRun = {
  action_run_id: string;
  approval_request_id: string;
  status: string;
  verification_result?: { status: string; summary: string };
};

type OperationRow = {
  audit_id: number;
  created_at: string;
  actor_name: string;
  source: string;
  summary: string;
  result: string;
};

type Props = {
  kind: 'inspection' | 'incident' | 'approval' | 'activity';
  assetId: string;
  collectionJobs: RelatedCollectionJob[];
  collectionRuns: RelatedCollectionRun[];
  incidents: RelatedIncident[];
  approvals: RelatedApproval[];
  actionRuns: RelatedActionRun[];
  request: ApiRequest;
};

const statusText: Record<string, string> = {
  success: '成功', failed: '失败', partial_failure: '部分失败', queued: '排队中', running: '运行中',
  open: '未处理', resolved: '已解决', pending: '待审批', approved: '已批准', rejected: '已拒绝', cancelled: '已取消',
};
const severityText: Record<string, string> = { critical: '严重', high: '高', medium: '中', low: '低' };
const sourceText: Record<string, string> = { api: '管理后台', console: '控制台', im: '消息接入', scheduler: '定时任务', worker: '后台任务', system: '系统' };

function statusColor(value: string) {
  if (value === 'success' || value === 'approved' || value === 'resolved') return 'green';
  if (value === 'failed' || value === 'rejected') return 'red';
  if (value === 'pending' || value === 'partial_failure') return 'gold';
  return 'blue';
}

function severityColor(value: string) {
  if (value === 'critical' || value === 'high') return 'red';
  if (value === 'medium') return 'gold';
  return 'blue';
}

function formatTime(value?: string | null) {
  return formatChinaTime(value);
}

const empty = (label: string) => <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={`暂无${label}`} />;

export function AssetRelatedRecords({ kind, assetId, collectionJobs, collectionRuns, incidents, approvals, actionRuns, request }: Props) {
  const [operations, setOperations] = useState<OperationRow[]>([]);
  const [activityLoading, setActivityLoading] = useState(false);
  const [activityError, setActivityError] = useState<string | null>(null);

  const relatedJobIds = useMemo(
    () => new Set(collectionJobs.filter((job) => job.asset_ids.includes(assetId)).map((job) => job.job_id)),
    [assetId, collectionJobs],
  );
  const relatedCollectionRuns = useMemo(
    () => collectionRuns.filter((run) => relatedJobIds.has(run.job_id)),
    [collectionRuns, relatedJobIds],
  );
  const relatedIncidents = useMemo(
    () => incidents.filter((incident) => incident.asset_ids.includes(assetId)),
    [assetId, incidents],
  );
  const relatedIncidentIds = useMemo(() => new Set(relatedIncidents.map((incident) => incident.incident_id)), [relatedIncidents]);
  const relatedApprovals = useMemo(
    () => approvals.filter((approval) => relatedIncidentIds.has(approval.incident_id)),
    [approvals, relatedIncidentIds],
  );
  const relatedApprovalIds = useMemo(() => new Set(relatedApprovals.map((approval) => approval.approval_request_id)), [relatedApprovals]);
  const relatedActions = useMemo(
    () => actionRuns.filter((action) => relatedApprovalIds.has(action.approval_request_id)),
    [actionRuns, relatedApprovalIds],
  );

  useEffect(() => {
    if (kind !== 'activity') return;
    setActivityLoading(true);
    request<{ items: OperationRow[] }>(`/api/operations?object=${encodeURIComponent(assetId)}&page_size=50`)
      .then((response) => { setOperations(response.items); setActivityError(null); })
      .catch(() => setActivityError('资产活动记录加载失败，请稍后重试。'))
      .finally(() => setActivityLoading(false));
  }, [assetId, kind, request]);

  if (kind === 'inspection') {
    return <Table rowKey="run_id" size="small" pagination={{ pageSize: 8, hideOnSinglePage: true }} dataSource={relatedCollectionRuns} locale={{ emptyText: empty('巡检记录') }} columns={[
      { title: '运行 ID', dataIndex: 'run_id', render: (value: string) => <Typography.Text code>{value}</Typography.Text> },
      { title: '任务', dataIndex: 'job_id', render: (value: string) => collectionJobs.find((job) => job.job_id === value)?.name ?? value },
      { title: '触发方式', dataIndex: 'trigger_source', render: (value: string) => value === 'schedule' ? '定时' : '手动' },
      { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
      { title: '开始时间', dataIndex: 'started_at', render: formatTime },
    ]} />;
  }

  if (kind === 'incident') {
    return <Table rowKey="incident_id" size="small" pagination={{ pageSize: 8, hideOnSinglePage: true }} dataSource={relatedIncidents} locale={{ emptyText: empty('关联事件') }} columns={[
      { title: '事件', dataIndex: 'title' },
      { title: '级别', dataIndex: 'severity', render: (value: string) => <Tag color={severityColor(value)}>{severityText[value] ?? value}</Tag> },
      { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
      { title: '事件 ID', dataIndex: 'incident_id', render: (value: string) => <Typography.Text code>{value}</Typography.Text> },
    ]} />;
  }

  if (kind === 'approval') {
    const rows = relatedApprovals.map((approval) => ({
      ...approval,
      action: relatedActions.find((action) => action.approval_request_id === approval.approval_request_id),
    }));
    return <Table rowKey="approval_request_id" size="small" pagination={{ pageSize: 8, hideOnSinglePage: true }} dataSource={rows} locale={{ emptyText: empty('审批执行记录') }} columns={[
      { title: '执行项', render: (_, row) => row.capability_id || row.playbook_id || '-' },
      { title: '审批状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
      { title: '执行状态', render: (_, row) => row.action ? <Tag color={statusColor(row.action.status)}>{statusText[row.action.status] ?? row.action.status}</Tag> : '-' },
      { title: '验证结果', render: (_, row) => row.action?.verification_result?.summary ?? '-' },
    ]} />;
  }

  return <>
    {activityError ? <Alert className="asset-activity-alert" type="warning" showIcon message={activityError} /> : null}
    <Table rowKey="audit_id" size="small" loading={activityLoading} pagination={{ pageSize: 8, hideOnSinglePage: true }} dataSource={operations} locale={{ emptyText: empty('活动记录') }} columns={[
      { title: '时间', dataIndex: 'created_at', render: formatTime },
      { title: '操作者', dataIndex: 'actor_name' },
      { title: '来源', dataIndex: 'source', render: (value: string) => sourceText[value] ?? value },
      { title: '操作', dataIndex: 'summary' },
      { title: '结果', dataIndex: 'result', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
    ]} />
  </>;
}
