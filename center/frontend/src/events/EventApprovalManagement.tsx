import { useEffect, useState } from 'react';
import { Alert, Button, Card, Descriptions, Drawer, Space, Statistic, Table, Tag } from 'antd';
import { formatChinaTime } from '../time';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type IncidentRow = {
  incident_id: string;
  title: string;
  severity: string;
  status: string;
  asset_ids: string[];
  evidence: unknown[];
  latest_analysis?: LatestAnalysis;
};

export type LatestAnalysis = {
  analysis_id: string;
  status?: 'queued' | 'completed';
  summary: string;
  severity: string;
  confidence?: number | null;
  possible_causes: unknown[];
  evidence: unknown[];
  suggested_actions: unknown[];
  recommended_playbooks: Array<{ playbook_id?: string; risk_level?: string }>;
  need_human_approval: boolean;
  approval_required: boolean;
  created_at: string;
};

export type ApprovalRow = {
  approval_request_id: string;
  incident_id: string;
  playbook_id?: string | null;
  capability_id?: string | null;
  risk_level: string;
  status: string;
  channel_id: string;
  approval_group: string;
  params: Record<string, unknown>;
  public_approval_token?: string;
  plan_id?: string | null;
  plan_hash?: string | null;
  policy_version?: string | null;
  policy_hash?: string | null;
};

export type ActionRunRow = {
  action_run_id: string;
  approval_request_id: string;
  status: string;
  stdout?: string | null;
  stderr?: string | null;
  exit_code?: number | null;
  verification_result?: { status: string; summary: string; checks: Array<{ name: string; status: string; message: string }> };
  session_id?: string | null;
  plan_id?: string | null;
  grant_id?: string | null;
  result_summary?: {
    status?: string;
    check_count?: number;
    verification_status?: string;
    checks?: Array<{ name?: string; status?: string }>;
    filesystems?: Array<Record<string, string>>;
    directory_entries?: string[];
    command_count?: number;
    command_results?: Array<{
      command_hash?: string;
      stdout?: string;
      stderr?: string;
      exit_code?: number;
    }>;
    error_category?: string;
    tool_invoked?: boolean;
  };
  output_redacted?: boolean;
};

type SharedProps = {
  role: 'system_admin' | 'operations_user';
  loading: boolean;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

type EventProps = SharedProps & {
  incidents: IncidentRow[];
  openCount: number;
  highCount: number;
  aiCount: number;
  onCreateApproval: (incident: IncidentRow) => void;
};

type ApprovalProps = SharedProps & {
  approvals: ApprovalRow[];
  actionRuns: ActionRunRow[];
  pendingCount: number;
  successRate: number;
};

const statusText: Record<string, string> = {
  open: '未处理', resolved: '已解决', pending: '待审批', approved: '已批准', rejected: '已拒绝',
  queued: '排队中', running: '运行中', success: '成功', failed: '失败', cancelled: '已取消', partial_failure: '部分失败',
};
const severityText: Record<string, string> = { critical: '严重', high: '高', medium: '中', low: '低' };

function postBody(body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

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

function aiAnalysisStatus(analysis?: LatestAnalysis) {
  if (!analysis) return { color: 'default', label: '未分析' };
  if (analysis.status === 'queued') return { color: 'processing', label: '分析中' };
  if (analysis.approval_required) return { color: 'gold', label: '可发起审批' };
  return { color: 'green', label: '无需审批' };
}

function listText(items: unknown[]) {
  const text = items.map((item) => {
    if (typeof item === 'string') return item;
    if (item && typeof item === 'object') {
      const value = item as Record<string, unknown>;
      return String(value.title ?? value.name ?? value.message ?? value.reason ?? value.playbook_id ?? JSON.stringify(value));
    }
    return String(item);
  }).filter(Boolean);
  return text.length ? text.join('；') : '无';
}

function JsonDetail({ value }: { value: unknown }) {
  return <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>;
}

function EventDetail({ incident }: { incident: IncidentRow }) {
  const analysis = incident.latest_analysis;
  const status = aiAnalysisStatus(analysis);
  return <Space direction="vertical" size={16} className="full-width">
    <Descriptions bordered size="small" column={1}>
      <Descriptions.Item label="事件 ID">{incident.incident_id}</Descriptions.Item>
      <Descriptions.Item label="风险级别"><Tag color={severityColor(incident.severity)}>{severityText[incident.severity] ?? incident.severity}</Tag></Descriptions.Item>
      <Descriptions.Item label="处理状态"><Tag color={statusColor(incident.status)}>{statusText[incident.status] ?? incident.status}</Tag></Descriptions.Item>
      <Descriptions.Item label="关联资产">{incident.asset_ids.join('，') || '无'}</Descriptions.Item>
    </Descriptions>
    {analysis ? <>
      <Alert
        type={analysis.status === 'queued' ? 'info' : (analysis.approval_required ? 'warning' : 'success')}
        showIcon
        message={analysis.status === 'queued'
          ? 'AI 分析进行中'
          : (analysis.approval_required ? 'AI 已给出可执行处理建议，需要人工审批后才能执行。' : 'AI 分析已完成，当前无需发起审批。')}
        description={analysis.summary}
      />
      <Descriptions bordered size="small" column={1} title="AI 分析结果">
        <Descriptions.Item label="分析时间">{formatChinaTime(analysis.created_at)}</Descriptions.Item>
        <Descriptions.Item label="AI 风险判断"><Tag color={severityColor(analysis.severity)}>{severityText[analysis.severity] ?? analysis.severity}</Tag></Descriptions.Item>
        <Descriptions.Item label="置信度">{analysis.confidence === null || analysis.confidence === undefined ? '无' : `${Math.round(analysis.confidence * 100)}%`}</Descriptions.Item>
        <Descriptions.Item label="可能原因">{listText(analysis.possible_causes)}</Descriptions.Item>
        <Descriptions.Item label="处理建议">{listText(analysis.suggested_actions)}</Descriptions.Item>
        <Descriptions.Item label="推荐执行项">{analysis.recommended_playbooks.length ? analysis.recommended_playbooks.map((item) => item.playbook_id).filter(Boolean).join('，') : '无'}</Descriptions.Item>
        <Descriptions.Item label="审批判断"><Tag color={status.color}>{status.label}</Tag></Descriptions.Item>
      </Descriptions>
    </> : <Alert type="info" showIcon message="尚未进行 AI 分析" description="完成 AI 分析后，这里会保留分析结论、处理建议和审批判断。" />}
  </Space>;
}

export function EventCenter({ incidents, openCount, highCount, aiCount, role, loading, working, request, runAction, onCreateApproval }: EventProps) {
  const canManage = role === 'system_admin' || role === 'operations_user';
  const [detail, setDetail] = useState<{ title: string; incident: IncidentRow } | null>(null);
  // While a queued analysis is open in the drawer, poll the incident list and
  // swap in the completed analysis once it lands. Polls reschedule with
  // setTimeout (never setInterval) so a slow fetch cannot overlap the next.
  useEffect(() => {
    if (!detail || detail.incident.latest_analysis?.status !== 'queued') return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const rows = await request<{ items: IncidentRow[] }>('/api/incidents');
        const updated = rows.items.find((row) => row.incident_id === detail.incident.incident_id);
        if (!cancelled && updated && (!updated.latest_analysis || updated.latest_analysis.status !== 'queued')) {
          setDetail({ title: detail.title, incident: updated });
          return;
        }
      } catch {
        // transient fetch failure — keep polling
      }
      if (!cancelled) timer = window.setTimeout(poll, 5000);
    };
    timer = window.setTimeout(poll, 5000);
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [detail, request]);
  return <>
    <div className="summary-grid">
      <Card size="small" loading={loading}><Statistic title="事件总数" value={incidents.length} /></Card>
      <Card size="small" loading={loading}><Statistic title="未处理事件" value={openCount} /></Card>
      <Card size="small" loading={loading}><Statistic title="高危事件" value={highCount} /></Card>
      <Card size="small" loading={loading}><Statistic title="AI 分析" value={aiCount} /></Card>
    </div>
    <section className="single-panel">
      <Card title="事件列表" size="small" loading={loading}>
        <Table rowKey="incident_id" size="small" pagination={{ pageSize: 15, hideOnSinglePage: true }} dataSource={incidents} columns={[
          { title: '标题', dataIndex: 'title' },
          { title: '级别', dataIndex: 'severity', render: (value: string) => <Tag color={severityColor(value)}>{severityText[value] ?? value}</Tag> },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
          { title: 'AI 判断', dataIndex: 'latest_analysis', render: (value: LatestAnalysis | undefined) => { const status = aiAnalysisStatus(value); return <Tag color={status.color}>{status.label}</Tag>; } },
          { title: '关联资产', dataIndex: 'asset_ids', render: (value: string[]) => value?.join('，') || '-' },
          { title: '操作', render: (_, row: IncidentRow) => <Space size={6} wrap>
            <Button size="small" onClick={() => setDetail({ title: `事件详情：${row.title}`, incident: row })}>查看详情</Button>
            {canManage ? <Button size="small" loading={working} onClick={() => runAction('AI 分析完成', async () => {
              const result = await request<LatestAnalysis>(`/api/incidents/${row.incident_id}/analyze`, postBody({ data_policy: 'controlled_raw' }));
              setDetail({ title: `AI 分析：${row.title}`, incident: { ...row, latest_analysis: result } });
              return result;
            })}>AI 分析</Button> : null}
            {canManage && row.latest_analysis?.approval_required ? <Button size="small" type="primary" onClick={() => onCreateApproval(row)}>发起审批</Button> : null}
          </Space> },
        ]} />
      </Card>
    </section>
    <Drawer title={detail?.title} width="min(680px, 100vw)" open={Boolean(detail)} onClose={() => setDetail(null)}>{detail ? <EventDetail incident={detail.incident} /> : null}</Drawer>
  </>;
}

export function ApprovalCenter({ approvals, actionRuns, pendingCount, successRate, role, loading, working, request, runAction }: ApprovalProps) {
  const canManage = role === 'system_admin';
  const [detail, setDetail] = useState<{ title: string; content: React.ReactNode } | null>(null);
  return <>
    <div className="summary-grid">
      <Card size="small" loading={loading}><Statistic title="审批总数" value={approvals.length} /></Card>
      <Card size="small" loading={loading}><Statistic title="待审批" value={pendingCount} /></Card>
      <Card size="small" loading={loading}><Statistic title="执行记录" value={actionRuns.length} /></Card>
      <Card size="small" loading={loading}><Statistic title="执行成功率" value={successRate} suffix="%" /></Card>
    </div>
    <section className="workbench">
      <Card title="审批请求" size="small" loading={loading}>
        <Table rowKey="approval_request_id" size="small" pagination={{ pageSize: 10, hideOnSinglePage: true }} dataSource={approvals} columns={[
          { title: '审批 ID', dataIndex: 'approval_request_id' },
          { title: 'Playbook', dataIndex: 'playbook_id' },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
          { title: '操作', render: (_, row: ApprovalRow) => <Space size={6} wrap>
            <Button size="small" onClick={() => setDetail({ title: `审批详情：${row.approval_request_id}`, content: <JsonDetail value={row} /> })}>查看详情</Button>
            {canManage ? <Button size="small" type="primary" disabled={row.status !== 'pending'} loading={working} onClick={() => runAction('审批已批准', () => request(`/api/approvals/${row.approval_request_id}/approve`, postBody({})))}>批准</Button> : null}
            {canManage ? <Button size="small" danger disabled={row.status !== 'pending'} loading={working} onClick={() => runAction('审批已拒绝', () => request(`/api/approvals/${row.approval_request_id}/reject`, postBody({})))}>拒绝</Button> : null}
          </Space> },
        ]} />
      </Card>
      <Card title="执行记录" size="small" loading={loading}>
        <Table rowKey="action_run_id" size="small" pagination={{ pageSize: 10, hideOnSinglePage: true }} dataSource={actionRuns} columns={[
          { title: '执行 ID', dataIndex: 'action_run_id' },
          { title: '审批 ID', dataIndex: 'approval_request_id' },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
          { title: '验证', dataIndex: 'verification_result', render: (value: ActionRunRow['verification_result']) => value?.summary || '-' },
          { title: '操作', render: (_, row: ActionRunRow) => <Button size="small" onClick={() => setDetail({ title: `执行详情：${row.action_run_id}`, content: renderActionRunDetail(row) })}>查看详情</Button> },
        ]} />
      </Card>
    </section>
    <Drawer title={detail?.title} width="min(680px, 100vw)" open={Boolean(detail)} onClose={() => setDetail(null)}>{detail?.content}</Drawer>
  </>;
}

function renderActionRunDetail(row: ActionRunRow) {
  const checks = row.verification_result?.checks ?? [];
  const failedCheck = checks.find((check) => check.status !== 'success');
  const failureReason = row.status === 'success' ? '无' : (failedCheck?.message || row.stderr || '执行失败，请检查错误输出和验证检查。');
  return <Space direction="vertical" size={14} className="full-width">
    <Card title="基础信息" size="small"><Descriptions bordered size="small" column={1}>
      <Descriptions.Item label="执行 ID">{row.action_run_id}</Descriptions.Item>
      <Descriptions.Item label="审批 ID">{row.approval_request_id}</Descriptions.Item>
      <Descriptions.Item label="状态"><Tag color={statusColor(row.status)}>{statusText[row.status] ?? row.status}</Tag></Descriptions.Item>
      <Descriptions.Item label="退出码">{row.exit_code ?? '-'}</Descriptions.Item>
      <Descriptions.Item label="验证结果">{row.verification_result ? <Tag color={statusColor(row.verification_result.status)}>{row.verification_result.summary}</Tag> : '暂无'}</Descriptions.Item>
    </Descriptions></Card>
    <Alert type={row.status === 'success' ? 'success' : 'error'} showIcon message={row.status === 'success' ? '执行成功' : '失败原因'} description={failureReason} />
    <Card title="验证检查" size="small"><Table className="verification-check-list" rowKey="name" size="small" pagination={false} dataSource={checks} columns={[
      { title: '检查项', dataIndex: 'name' },
      { title: '检查结果', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
      { title: '说明', dataIndex: 'message' },
    ]} /></Card>
    <section className="action-output"><Card title="标准输出" size="small"><pre className="code-block">{row.stdout || '无'}</pre></Card><Card title="错误输出" size="small"><pre className="code-block">{row.stderr || '无'}</pre></Card></section>
    <details><summary>查看原始数据</summary><JsonDetail value={row} /></details>
  </Space>;
}
