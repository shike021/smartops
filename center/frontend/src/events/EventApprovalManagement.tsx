import { useState } from 'react';
import { Alert, Button, Card, Descriptions, Drawer, Space, Statistic, Table, Tag } from 'antd';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type IncidentRow = {
  incident_id: string;
  title: string;
  severity: string;
  status: string;
  asset_ids: string[];
  evidence: unknown[];
};

export type ApprovalRow = {
  approval_request_id: string;
  incident_id: string;
  playbook_id: string;
  risk_level: string;
  status: string;
  channel_id: string;
  approval_group: string;
  params: Record<string, unknown>;
  public_approval_token?: string;
};

export type ActionRunRow = {
  action_run_id: string;
  approval_request_id: string;
  status: string;
  stdout?: string | null;
  stderr?: string | null;
  exit_code?: number | null;
  verification_result?: { status: string; summary: string; checks: Array<{ name: string; status: string; message: string }> };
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

function JsonDetail({ value }: { value: unknown }) {
  return <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>;
}

export function EventCenter({ incidents, openCount, highCount, aiCount, role, loading, working, request, runAction, onCreateApproval }: EventProps) {
  const canManage = role === 'system_admin' || role === 'operations_user';
  const [detail, setDetail] = useState<{ title: string; content: React.ReactNode } | null>(null);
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
          { title: '关联资产', dataIndex: 'asset_ids', render: (value: string[]) => value?.join('，') || '-' },
          { title: '操作', render: (_, row: IncidentRow) => <Space size={6} wrap>
            <Button size="small" onClick={() => setDetail({ title: `事件详情：${row.title}`, content: <JsonDetail value={row} /> })}>查看详情</Button>
            {canManage ? <Button size="small" loading={working} onClick={() => runAction('AI 分析完成', async () => {
              const result = await request(`/api/incidents/${row.incident_id}/analyze`, postBody({ data_policy: 'controlled_raw' }));
              setDetail({ title: `AI 分析：${row.title}`, content: <JsonDetail value={result} /> });
              return result;
            })}>AI 分析</Button> : null}
            {canManage ? <Button size="small" type="primary" onClick={() => onCreateApproval(row)}>发起审批</Button> : null}
          </Space> },
        ]} />
      </Card>
    </section>
    <Drawer title={detail?.title} width="min(680px, 100vw)" open={Boolean(detail)} onClose={() => setDetail(null)}>{detail?.content}</Drawer>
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
