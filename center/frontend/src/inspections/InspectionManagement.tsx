import { useState } from 'react';
import { Button, Card, Descriptions, Drawer, Space, Statistic, Switch, Table, Tag, Tooltip, Typography } from 'antd';
import { Play, Plus } from 'lucide-react';
import { formatChinaTime } from '../time';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type CollectionJobRow = {
  job_id: string;
  name: string;
  asset_ids: string[];
  template_id: string;
  schedule: string;
  timezone: string;
  next_run_at?: string | null;
  last_run_at?: string | null;
  enabled: boolean;
  created_at?: string | null;
};

export type CollectionRunRow = {
  run_id: string;
  job_id: string;
  status: string;
  trigger_source: 'manual' | 'schedule';
  total_assets: number;
  success_assets: number;
  failed_assets: number;
  started_at?: string | null;
  ended_at?: string | null;
};

export type CollectionTemplate = {
  id: string;
  target_asset_types: string[];
  commands: Array<{ id: string; command: string; source_type: string; timeout: number }>;
};

type Props = {
  jobs: CollectionJobRow[];
  runs: CollectionRunRow[];
  templates: CollectionTemplate[];
  healthPercent: number;
  role: 'system_admin' | 'operations_user';
  loading: boolean;
  working: boolean;
  onCreate: () => void;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

const schedulePresets: Record<string, string> = {
  '*/5 * * * *': '每 5 分钟',
  '0 * * * *': '每小时',
  '0 2 * * *': '每天 02:00',
  '0 9 * * 1-5': '工作日 09:00',
};
const assetTypeText: Record<string, string> = { host_linux: 'Linux 主机', nginx: 'Nginx', caddy: 'Caddy' };
const statusText: Record<string, string> = {
  queued: '排队中', running: '运行中', success: '成功', failed: '失败', partial_failure: '部分失败', cancelled: '已取消',
};

function postBody(body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function statusColor(value: string) {
  if (value === 'success') return 'green';
  if (value === 'failed') return 'red';
  if (value === 'partial_failure') return 'gold';
  return 'blue';
}

function formatTime(value?: string | null) {
  return formatChinaTime(value);
}

function scheduleLabel(value: string) {
  if (value === 'manual') return '手动运行';
  return schedulePresets[value] ?? value;
}

function runMessage(run: CollectionRunRow) {
  if (run.status === 'queued') return '任务已进入队列，正在等待执行。';
  if (run.status === 'running') return '任务正在执行，请稍候查看结果。';
  if (run.status === 'success') return '全部资产巡检成功。';
  if (run.status === 'partial_failure') return '部分资产巡检未完成，请检查资产连通性与凭据配置。';
  if (run.status === 'failed') return '巡检未完成，请检查资产连通性、凭据和任务配置后重试。';
  if (run.status === 'cancelled') return '任务已取消，未继续执行。';
  return '运行状态已更新，请刷新后查看。';
}

function JsonDetail({ value }: { value: unknown }) {
  return <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>;
}

export function InspectionManagement({ jobs, runs, templates, healthPercent, role, loading, working, onCreate, request, runAction }: Props) {
  const canManage = role === 'system_admin' || role === 'operations_user';
  const [detail, setDetail] = useState<{ title: string; content: React.ReactNode } | null>(null);

  async function openRunDetail(run: CollectionRunRow) {
    await runAction('运行详情已加载', async () => {
      const current = await request<CollectionRunRow>(`/api/collection/runs/${run.run_id}`);
      setDetail({ title: `${current.status === 'failed' || current.status === 'partial_failure' ? '失败详情' : '运行详情'}：${current.run_id}`, content: <RunDetail run={current} /> });
      return current;
    }, false);
  }

  return <>
    {canManage ? <div className="page-actions"><Button type="primary" icon={<Plus size={16} />} onClick={onCreate}>新建巡检任务</Button></div> : null}
    <div className="summary-grid">
      <Card size="small" loading={loading}><Statistic title="巡检任务" value={jobs.length} /></Card>
      <Card size="small" loading={loading}><Statistic title="巡检运行" value={runs.length} /></Card>
      <Card size="small" loading={loading}><Statistic title="排队/运行" value={runs.filter((run) => run.status === 'queued' || run.status === 'running').length} /></Card>
      <Card size="small" loading={loading}><Statistic title="失败巡检" value={runs.filter((run) => run.status === 'failed' || run.status === 'partial_failure').length} /></Card>
      <Card size="small" loading={loading}><Statistic title="巡检健康度" value={healthPercent} suffix="%" /></Card>
    </div>
    <section className="workbench">
      <Card title="巡检任务" size="small" loading={loading}>
        <Table rowKey="job_id" size="small" pagination={false} dataSource={jobs} columns={[
          { title: '任务', dataIndex: 'name' },
          { title: '模板', dataIndex: 'template_id' },
          { title: '资产数', dataIndex: 'asset_ids', render: (value: string[]) => value.length },
          { title: '调度', dataIndex: 'schedule', render: scheduleLabel },
          { title: '时区', dataIndex: 'timezone', render: (value: string) => value || '-' },
          { title: '下一次运行', dataIndex: 'next_run_at', render: formatTime },
          { title: '最近运行', dataIndex: 'last_run_at', render: formatTime },
          { title: '计划状态', dataIndex: 'enabled', render: (enabled: boolean, row: CollectionJobRow) => <Tooltip title={enabled ? '停用计划' : '启用计划'}><Switch size="small" checked={enabled} disabled={!canManage} loading={working} aria-label={enabled ? '停用计划' : '启用计划'} onChange={() => {
            const endpoint = enabled ? `/api/collection/jobs/${row.job_id}/disable` : `/api/collection/jobs/${row.job_id}/enable`;
            return runAction(enabled ? '巡检计划已停用' : '巡检计划已启用', () => request(endpoint, postBody({})));
          }} /></Tooltip> },
          { title: '操作', render: (_, row: CollectionJobRow) => <Space size={6}>
            {canManage ? <Button size="small" icon={<Play size={14} />} loading={working} onClick={() => runAction('巡检任务已运行', async () => {
              const result = await request(`/api/collection/jobs/${row.job_id}/run`, postBody({}));
              setDetail({ title: `运行已入队：${row.name}`, content: <JsonDetail value={result} /> });
              return result;
            })}>立即运行</Button> : null}
            <Button size="small" onClick={() => setDetail({ title: `巡检任务：${row.name}`, content: <JsonDetail value={row} /> })}>查看详情</Button>
          </Space> },
        ]} />
      </Card>
      <Card title="巡检模板" size="small" loading={loading}>
        <Table rowKey="id" size="small" pagination={false} dataSource={templates} columns={[
          { title: '模板 ID', dataIndex: 'id' },
          { title: '适用资产', dataIndex: 'target_asset_types', render: (value: string[]) => value.map((item) => assetTypeText[item] ?? item).join('，') },
          { title: '命令数', dataIndex: 'commands', render: (value: unknown[]) => value.length },
          { title: '操作', render: (_, row: CollectionTemplate) => <Button size="small" onClick={() => setDetail({ title: `模板详情：${row.id}`, content: <JsonDetail value={row} /> })}>查看详情</Button> },
        ]} />
      </Card>
    </section>
    <section className="single-panel">
      <Card title="运行历史" size="small" loading={loading}>
        <Table rowKey="run_id" size="small" pagination={{ pageSize: 10, hideOnSinglePage: true }} dataSource={runs} columns={[
          { title: '运行 ID', dataIndex: 'run_id' },
          { title: '任务 ID', dataIndex: 'job_id' },
          { title: '触发方式', dataIndex: 'trigger_source', render: (value: string) => value === 'schedule' ? '计划调度' : '手动运行' },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{statusText[value] ?? value}</Tag> },
          { title: '资产结果', render: (_, run: CollectionRunRow) => `共 ${run.total_assets}，成功 ${run.success_assets}，失败 ${run.failed_assets}` },
          { title: '开始时间', dataIndex: 'started_at', render: formatTime },
          { title: '结束时间', dataIndex: 'ended_at', render: formatTime },
          { title: '操作', render: (_, run: CollectionRunRow) => <Button size="small" onClick={() => void openRunDetail(run)}>{run.status === 'failed' || run.status === 'partial_failure' ? '失败详情' : '查看详情'}</Button> },
        ]} />
      </Card>
    </section>
    <Drawer title={detail?.title} width="min(680px, 100vw)" open={Boolean(detail)} onClose={() => setDetail(null)}>{detail?.content}</Drawer>
  </>;
}

function RunDetail({ run }: { run: CollectionRunRow }) {
  return <Descriptions column={1} bordered size="small">
    <Descriptions.Item label="运行 ID">{run.run_id}</Descriptions.Item>
    <Descriptions.Item label="任务 ID">{run.job_id}</Descriptions.Item>
    <Descriptions.Item label="状态"><Tag color={statusColor(run.status)}>{statusText[run.status] ?? run.status}</Tag></Descriptions.Item>
    <Descriptions.Item label="触发方式">{run.trigger_source === 'schedule' ? '计划调度' : '手动运行'}</Descriptions.Item>
    <Descriptions.Item label="资产结果">共 {run.total_assets}，成功 {run.success_assets}，失败 {run.failed_assets}</Descriptions.Item>
    <Descriptions.Item label="开始时间">{formatTime(run.started_at)}</Descriptions.Item>
    <Descriptions.Item label="结束时间">{formatTime(run.ended_at)}</Descriptions.Item>
    <Descriptions.Item label="运行说明">{runMessage(run)}</Descriptions.Item>
  </Descriptions>;
}
