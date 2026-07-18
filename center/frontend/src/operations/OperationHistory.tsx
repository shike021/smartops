import { useEffect, useState } from 'react';
import { Button, DatePicker, Descriptions, Drawer, Empty, Form, Input, Select, Space, Table, Tag, Tooltip } from 'antd';
import { Download, Filter, RotateCcw } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

type OperationRow = {
  audit_id: number;
  event_type: string;
  actor_name: string;
  actor_role?: string | null;
  source: string;
  action: string;
  object_type?: string | null;
  object_id?: string | null;
  result: string;
  risk_level?: string | null;
  source_ip?: string | null;
  summary: string;
  created_at: string;
  payload?: Record<string, unknown>;
};

type OperationResponse = {
  items: OperationRow[];
  total: number;
  page: number;
  page_size: number;
};

type DateValue = {
  startOf: (unit: 'day') => DateValue;
  add: (amount: number, unit: 'day') => DateValue;
  toISOString: () => string;
};

type FilterValues = {
  range?: [DateValue, DateValue];
  actor?: string;
  object?: string;
  source?: string;
  action?: string;
  result?: string;
};

const sourceText: Record<string, string> = {
  api: '管理后台',
  console: '控制台',
  im: '消息接入',
  scheduler: '定时任务',
  worker: '后台任务',
  system: '系统',
  legacy: '历史数据',
};

const resultText: Record<string, string> = {
  success: '成功',
  failed: '失败',
  skipped: '已跳过',
  neutral: '已记录',
};

const riskText: Record<string, string> = { low: '低', medium: '中', high: '高', critical: '严重' };

function queryString(filters: FilterValues, page = 1, pageSize = 20) {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (filters.range?.[0]) params.set('start', filters.range[0].startOf('day').toISOString());
  if (filters.range?.[1]) params.set('end', filters.range[1].add(1, 'day').startOf('day').toISOString());
  for (const key of ['actor', 'object', 'source', 'action', 'result'] as const) {
    const value = filters[key]?.trim();
    if (value) params.set(key, value);
  }
  return params.toString();
}

function resultColor(value: string) {
  if (value === 'success') return 'green';
  if (value === 'failed') return 'red';
  if (value === 'skipped') return 'gold';
  return 'default';
}

function riskColor(value?: string | null) {
  if (value === 'critical' || value === 'high') return 'red';
  if (value === 'medium') return 'gold';
  if (value === 'low') return 'blue';
  return 'default';
}

export function OperationHistory({ request }: { request: ApiRequest }) {
  const [form] = Form.useForm<FilterValues>();
  const [filters, setFilters] = useState<FilterValues>({});
  const [rows, setRows] = useState<OperationRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(true);
  const [detail, setDetail] = useState<OperationRow | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  async function load(nextFilters = filters, nextPage = page, nextPageSize = pageSize) {
    setLoading(true);
    try {
      const response = await request<OperationResponse>(`/api/operations?${queryString(nextFilters, nextPage, nextPageSize)}`);
      setRows(response.items);
      setTotal(response.total);
      setPage(response.page);
      setPageSize(response.page_size);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load({}, 1, 20);
  }, []);

  async function openDetail(row: OperationRow) {
    setDetail(row);
    setDetailLoading(true);
    try {
      setDetail(await request<OperationRow>(`/api/operations/${row.audit_id}`));
    } finally {
      setDetailLoading(false);
    }
  }

  function exportCsv() {
    const params = new URLSearchParams(queryString(filters, 1, 200));
    params.delete('page');
    params.delete('page_size');
    window.location.assign(`/api/operations/export?${params.toString()}`);
  }

  return (
    <section className="operation-history" aria-label="操作历史">
      <Form
        form={form}
        className="operation-filters"
        layout="vertical"
        onFinish={(values) => {
          setFilters(values);
          setPage(1);
          void load(values, 1, pageSize);
        }}
      >
        <Form.Item name="range" label="时间范围"><DatePicker.RangePicker allowClear /></Form.Item>
        <Form.Item name="actor" label="操作者"><Input allowClear placeholder="姓名或账号" /></Form.Item>
        <Form.Item name="object" label="操作对象"><Input allowClear placeholder="类型或 ID" /></Form.Item>
        <Form.Item name="source" label="来源"><Select allowClear options={Object.entries(sourceText).map(([value, label]) => ({ value, label }))} /></Form.Item>
        <Form.Item name="result" label="结果"><Select allowClear options={Object.entries(resultText).map(([value, label]) => ({ value, label }))} /></Form.Item>
        <Form.Item name="action" label="动作"><Input allowClear placeholder="例如 asset.update" /></Form.Item>
        <div className="operation-filter-actions">
          <Tooltip title="重置筛选"><Button icon={<RotateCcw size={16} />} onClick={() => { form.resetFields(); setFilters({}); void load({}, 1, pageSize); }} /></Tooltip>
          <Button htmlType="submit" type="primary" icon={<Filter size={16} />}>筛选</Button>
          <Button icon={<Download size={16} />} onClick={exportCsv}>导出</Button>
        </div>
      </Form>

      <Table
        rowKey="audit_id"
        size="small"
        loading={loading}
        dataSource={rows}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无操作记录" /> }}
        scroll={{ x: 1060 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (value) => `共 ${value} 条`,
          onChange: (nextPage, nextPageSize) => void load(filters, nextPage, nextPageSize),
        }}
        columns={[
          { title: '时间', dataIndex: 'created_at', width: 168, render: (value: string) => new Date(value).toLocaleString('zh-CN') },
          { title: '操作者', dataIndex: 'actor_name', width: 110 },
          { title: '来源', dataIndex: 'source', width: 96, render: (value: string) => sourceText[value] ?? value },
          { title: '操作', dataIndex: 'summary', width: 240, ellipsis: { showTitle: false }, render: (value: string) => <Tooltip title={value}>{value}</Tooltip> },
          { title: '对象', width: 180, render: (_, row) => row.object_id ? `${row.object_type ?? '-'} / ${row.object_id}` : row.object_type ?? '-' },
          { title: '风险', dataIndex: 'risk_level', width: 76, render: (value: string | null) => value ? <Tag color={riskColor(value)}>{riskText[value] ?? value}</Tag> : '-' },
          { title: '结果', dataIndex: 'result', width: 86, render: (value: string) => <Tag color={resultColor(value)}>{resultText[value] ?? value}</Tag> },
          { title: '详情', fixed: 'right', width: 78, render: (_, row) => <Button type="link" size="small" onClick={() => void openDetail(row)}>查看</Button> },
        ]}
      />

      <Drawer title="操作详情" width="min(640px, 100vw)" open={Boolean(detail)} loading={detailLoading} onClose={() => setDetail(null)}>
        {detail ? <Space direction="vertical" size={16} className="full-width">
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="时间">{new Date(detail.created_at).toLocaleString('zh-CN')}</Descriptions.Item>
            <Descriptions.Item label="操作者">{detail.actor_name}</Descriptions.Item>
            <Descriptions.Item label="来源">{sourceText[detail.source] ?? detail.source}</Descriptions.Item>
            <Descriptions.Item label="动作">{detail.action}</Descriptions.Item>
            <Descriptions.Item label="对象">{detail.object_type ?? '-'} / {detail.object_id ?? '-'}</Descriptions.Item>
            <Descriptions.Item label="结果"><Tag color={resultColor(detail.result)}>{resultText[detail.result] ?? detail.result}</Tag></Descriptions.Item>
            <Descriptions.Item label="摘要">{detail.summary}</Descriptions.Item>
            <Descriptions.Item label="来源地址">{detail.source_ip ?? '-'}</Descriptions.Item>
          </Descriptions>
          <pre className="code-block">{JSON.stringify(detail.payload ?? {}, null, 2)}</pre>
        </Space> : null}
      </Drawer>
    </section>
  );
}
