import { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Descriptions, Empty, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { Play, Plus, Star, Trash2 } from 'lucide-react';
import type { ReactNode } from 'react';
import type { AssetRow, CredentialRow } from './AssetManagement';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;
type BindingRow = {
  binding_id: string;
  asset_id: string;
  credential_id: string;
  protocol: string;
  purpose: string;
  username_override?: string | null;
  is_default: boolean;
  created_at?: string | null;
  updated_at?: string | null;
};
type ConnectionTestResult = {
  binding_id?: string | null;
  protocol: string;
  status: string;
  exit_code?: number | null;
  duration_ms?: number | null;
  stdout?: string;
  stderr?: string;
};
type BindingFormValues = { credential_id: string; protocol: string; purpose: string; username_override?: string; is_default?: boolean };
type Props = {
  asset: AssetRow;
  credentials: CredentialRow[];
  role: 'system_admin' | 'operations_user';
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

function jsonRequest(method: 'POST' | 'PATCH' | 'DELETE', body?: unknown): RequestInit {
  return body === undefined ? { method } : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function formatTime(value?: string | null) {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

export function AssetCredentialBindings({ asset, credentials, role, working, request, runAction }: Props) {
  const [bindings, setBindings] = useState<BindingRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [testResult, setTestResult] = useState<ConnectionTestResult | null>(null);
  const [form] = Form.useForm<BindingFormValues>();
  const readonly = role !== 'system_admin' && role !== 'operations_user';

  async function loadBindings() {
    setLoading(true);
    try {
      const response = await request<{ items: BindingRow[] }>(`/api/assets/${asset.asset_id}/credential-bindings`);
      setBindings(response.items);
      setLoadError(null);
    } catch (error) {
      setBindings([]);
      setLoadError(error instanceof Error ? error.message : '账号凭据绑定加载失败，请刷新后重试。');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    setBindings([]);
    void loadBindings();
    setTestResult(null);
  }, [asset.asset_id]);

  function openAdd() {
    form.resetFields();
    form.setFieldsValue({ protocol: 'ssh', purpose: 'default', is_default: bindings.every((binding) => binding.protocol !== 'ssh') });
    setAdding(true);
  }

  async function addBinding(values: BindingFormValues) {
    const result = await runAction('凭据已绑定到资产', () => request(`/api/assets/${asset.asset_id}/credential-bindings`, jsonRequest('POST', {
      ...values,
      username_override: values.username_override?.trim() || null,
      purpose: values.purpose.trim(),
    })));
    if (result !== null) {
      setAdding(false);
      await loadBindings();
    }
  }

  async function testConnection(binding: BindingRow) {
    setTestResult(null);
    const result = await runAction('连接测试已完成', () => request<ConnectionTestResult>(`/api/assets/${asset.asset_id}/connection-tests`, jsonRequest('POST', {
      binding_id: binding.binding_id,
      protocol: binding.protocol,
      timeout: 10,
    })), false);
    if (result !== null) setTestResult(result as ConnectionTestResult);
  }

  async function makeDefault(binding: BindingRow) {
    const result = await runAction('默认凭据已更新', () => request(
      `/api/assets/${asset.asset_id}/credential-bindings/${binding.binding_id}`,
      jsonRequest('PATCH', { is_default: true }),
    ));
    if (result !== null) await loadBindings();
  }

  const legacyCredential = asset.credential_id ? credentials.find((item) => item.credential_id === asset.credential_id) : null;
  return <div className="asset-credential-bindings">
    {loadError ? <Alert type="warning" showIcon message={loadError} className="binding-alert" /> : null}
    {!bindings.length && asset.credential_id ? <Alert type="info" showIcon className="binding-alert" message="兼容凭据尚未回填为绑定记录" description={`当前资产仍引用旧凭据字段：${legacyCredential?.name ?? asset.credential_id}。它不是新的绑定记录，迁移回填完成前请勿将其视为已绑定。`} /> : null}
    <div className="binding-actions">
      <Typography.Text type="secondary">同一资产、协议只能有一个默认凭据。新增时可设为默认。</Typography.Text>
      {!readonly ? <Button type="primary" icon={<Plus size={16} />} onClick={openAdd}>添加绑定</Button> : null}
    </div>
    <Table
      rowKey="binding_id"
      size="small"
      loading={loading}
      pagination={false}
      scroll={{ x: 900 }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无凭据绑定" /> }}
      dataSource={bindings}
      columns={[
        { title: '协议', dataIndex: 'protocol', width: 90 },
        { title: '用途', dataIndex: 'purpose', width: 110 },
        { title: '账号凭据', dataIndex: 'credential_id', width: 176, render: (value: string) => credentials.find((credential) => credential.credential_id === value)?.name ?? value },
        { title: '账号', dataIndex: 'username_override', width: 126, render: (value: string | null | undefined, row: BindingRow) => value || credentials.find((credential) => credential.credential_id === row.credential_id)?.username || '-' },
        { title: '默认', dataIndex: 'is_default', width: 74, render: (value: boolean) => value ? <Tag color="blue">默认</Tag> : '-' },
        { title: '状态', width: 94, render: (_, row: BindingRow) => {
          const credential = credentials.find((item) => item.credential_id === row.credential_id);
          return <Tag color={credential?.is_active ? 'green' : 'default'}>{credential ? credential.is_active ? '启用' : '已停用' : '凭据缺失'}</Tag>;
        } },
        { title: '更新时间', dataIndex: 'updated_at', width: 168, render: formatTime },
        { title: '操作', fixed: 'right', width: readonly ? 56 : 164, render: (_, row: BindingRow) => <Space size={2}>
          {!readonly ? <TooltipButton title="测试连接" icon={<Play size={15} />} onClick={() => void testConnection(row)} loading={working} /> : null}
          {!readonly && !row.is_default ? <TooltipButton title="设为默认" icon={<Star size={15} />} onClick={() => void makeDefault(row)} loading={working} /> : null}
          {!readonly ? <Popconfirm title="解除此凭据绑定？" description="解除默认 SSH 凭据时，服务端会选择可用替代项或清空旧兼容字段。" okText="解除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void (async () => { const result = await runAction('凭据绑定已解除', () => request(`/api/assets/${asset.asset_id}/credential-bindings/${row.binding_id}`, jsonRequest('DELETE'))); if (result !== null) await loadBindings(); })()}><TooltipButton title="解除绑定" icon={<Trash2 size={15} />} danger /></Popconfirm> : null}
        </Space> },
      ]}
    />
    {testResult ? <Descriptions className="connection-test-result" title="最近一次连接测试" column={1} bordered size="small">
      <Descriptions.Item label="状态"><Tag color={testResult.status === 'success' ? 'green' : 'red'}>{testResult.status === 'success' ? '成功' : '失败'}</Tag></Descriptions.Item>
      <Descriptions.Item label="协议">{testResult.protocol}</Descriptions.Item>
      <Descriptions.Item label="退出码">{testResult.exit_code ?? '-'}</Descriptions.Item>
      <Descriptions.Item label="耗时">{testResult.duration_ms == null ? '-' : `${testResult.duration_ms} ms`}</Descriptions.Item>
      <Descriptions.Item label="标准输出"><pre className="connection-output">{testResult.stdout || '-'}</pre></Descriptions.Item>
      <Descriptions.Item label="错误输出"><pre className="connection-output">{testResult.stderr || '-'}</pre></Descriptions.Item>
    </Descriptions> : null}
    <Modal title={`添加账号凭据绑定：${asset.hostname}`} open={adding} confirmLoading={working} okText="保存绑定" cancelText="取消" onCancel={() => setAdding(false)} onOk={() => form.submit()}>
      <Form form={form} layout="vertical" requiredMark={false} onFinish={addBinding}>
        <Form.Item name="credential_id" label="账号凭据" rules={[{ required: true, message: '请选择可用凭据' }]}><Select options={credentials.filter((credential) => credential.is_active).map((credential) => ({ value: credential.credential_id, label: `${credential.name}${credential.username ? ` (${credential.username})` : ''}` }))} /></Form.Item>
        <Form.Item name="protocol" label="协议" rules={[{ required: true, message: '请选择协议' }]}><Select options={['ssh', 'https', 'http', 'snmp', 'jdbc'].map((value) => ({ value, label: value.toUpperCase() }))} /></Form.Item>
        <Form.Item name="purpose" label="用途" rules={[{ required: true, message: '请输入用途' }]}><Input placeholder="default" /></Form.Item>
        <Form.Item name="username_override" label="用户名覆盖"><Input placeholder="留空则使用凭据中的用户名" /></Form.Item>
        <Form.Item name="is_default" valuePropName="checked"><Checkbox>设为该协议的默认凭据</Checkbox></Form.Item>
      </Form>
    </Modal>
  </div>;
}

function TooltipButton({ title, icon, onClick, loading, danger }: { title: string; icon: ReactNode; onClick?: () => void; loading?: boolean; danger?: boolean }) {
  return <Tooltip title={title}><Button type="text" size="small" danger={danger} icon={icon} aria-label={title} onClick={onClick} loading={loading} /></Tooltip>;
}
