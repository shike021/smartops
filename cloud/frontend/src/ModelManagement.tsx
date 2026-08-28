import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { CheckCircle2, CircleAlert, KeyRound, Pencil, Plus, RefreshCcw, ShieldCheck, Trash2, XCircle } from 'lucide-react';

type Model = {
  model_id: string;
  provider_name: string;
  endpoint: string;
  auth_type: 'api_key' | 'chatgpt_device_code';
  adapter_type: 'openai_compatible' | 'codex_app_server';
  api_key_configured: boolean;
  upstream_model_id: string;
  reasoning_effort: string | null;
  service_tier: string | null;
  display_name: string;
  capabilities: string[];
  enabled: boolean;
  is_global_default: boolean;
  last_tested_at: string | null;
  last_test_status: string | null;
  last_test_latency_ms: number | null;
  last_test_error_category: string | null;
};

type LicenseRoute = {
  route_id: string;
  alias: string;
  workload: string;
  is_default: boolean;
};

type Route = {
  route_id: string;
  name: string;
  workload: string;
  enabled: boolean;
  target_count: number;
  targets: Array<{ model_id: string; model_name: string; provider_name: string; priority: number; available: boolean }>;
};

type ModelValues = { provider_name: string; auth_type: 'api_key'; endpoint?: string; api_key?: string; upstream_model_id: string; display_name: string; capabilities: string[]; enabled: boolean; is_global_default?: boolean };

const capabilityOptions = [
  { value: 'analysis', label: '分析' },
  { value: 'incident_triage', label: '事件分诊' },
  { value: 'reporting', label: '报告' },
];

export function ModelManagement() {
  const [models, setModels] = useState<Model[]>([]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [testingModelId, setTestingModelId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [modelDrawer, setModelDrawer] = useState<Model | 'create' | null>(null);
  const [modelForm] = Form.useForm<ModelValues>();

  const refresh = useCallback(async (options: { preserveError?: boolean } = {}) => {
    setLoading(true);
    try {
      const modelItems = await fetchItems<Model>('/api/cloud/ai/models');
      setModels(modelItems);
      if (!options.preserveError) setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  function openModel(value: Model | 'create') {
    setModelDrawer(value);
    modelForm.resetFields();
    if (value !== 'create') {
      if (value.auth_type !== 'api_key') {
        setError('旧版 ChatGPT 设备码模型已停用，请新建 API Key 模型替代。');
        setModelDrawer(null);
        return;
      }
      modelForm.setFieldsValue({
        provider_name: value.provider_name,
        auth_type: value.auth_type,
        endpoint: value.endpoint,
        upstream_model_id: value.upstream_model_id,
        display_name: value.display_name,
        capabilities: value.capabilities,
        enabled: value.enabled,
        is_global_default: value.is_global_default,
      });
    } else {
      modelForm.setFieldsValue({ auth_type: 'api_key', capabilities: ['analysis'], enabled: true });
    }
  }

  async function mutate(
    successMessage: string,
    action: () => Promise<unknown>,
    options: { refreshOnFailure?: boolean } = {},
  ) {
    setWorking(true);
    setError(null);
    try {
      await action();
      setNotice(successMessage);
      await refresh();
      return true;
    } catch (reason) {
      const message = errorMessage(reason);
      if (options.refreshOnFailure) await refresh({ preserveError: true });
      setError(message);
      return false;
    } finally {
      setWorking(false);
    }
  }

  async function saveModel(values: ModelValues) {
    const isCreate = modelDrawer === 'create';
    const payload: Record<string, unknown> = {
      ...values,
      adapter_type: 'openai_compatible',
    };
    if (!payload.api_key) delete payload.api_key;
    const saved = await mutate(isCreate ? '模型已创建' : '模型已更新', () => (
      isCreate
        ? apiJson('/api/cloud/ai/models', jsonRequest('POST', payload))
        : apiJson(`/api/cloud/ai/models/${(modelDrawer as Model).model_id}`, jsonRequest('PATCH', payload))
    ));
    if (saved) setModelDrawer(null);
  }

  function confirmDelete(id: string, name: string) {
    Modal.confirm({
      title: '删除模型',
      content: `将删除“${name}”。有关联模型路由、许可证授权或默认配置时，系统会拒绝删除。`,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: () => mutate('模型已删除', () => apiJson(`/api/cloud/ai/models/${id}`, { method: 'DELETE' })),
    });
  }

  async function testModel(model: Model) {
    setTestingModelId(model.model_id);
    try {
      await mutate(
        '模型连通性测试已完成',
        () => apiJson(`/api/cloud/ai/models/${model.model_id}/test`, { method: 'POST' }),
        { refreshOnFailure: true },
      );
    } finally {
      setTestingModelId(null);
    }
  }

  return (
    <div className="model-management">
      {error ? <Alert className="top-alert" type="warning" showIcon closable message="模型管理提示" description={error} onClose={() => setError(null)} /> : null}
      {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
      <div className="model-page-actions">
        <Space wrap>
          <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={() => void refresh()}>刷新</Button>
          <Button type="primary" icon={<Plus size={16} />} onClick={() => openModel('create')}>新建模型</Button>
        </Space>
      </div>

      <section className="model-panel">
        <Card title="托管模型" size="small" loading={loading} extra={<Typography.Text type="secondary">Cloud 仅保存加密 API Key 并中转模型请求</Typography.Text>}>
          <Table
            rowKey="model_id"
            size="small"
            pagination={false}
            scroll={{ x: 1360 }}
            dataSource={models}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无托管模型" /> }}
            columns={[
              { title: '显示名称', dataIndex: 'display_name', width: 145 },
              { title: '供应商', dataIndex: 'provider_name', width: 130 },
              { title: '认证方式', width: 170, render: (_, row: Model) => row.auth_type === 'api_key' ? 'API Key' : '旧配置（已停用）' },
              { title: '接口地址', dataIndex: 'endpoint', width: 190, ellipsis: true },
              { title: '上游模型 ID', dataIndex: 'upstream_model_id', width: 170, ellipsis: true },
              { title: '能力', width: 190, render: (_, row: Model) => <Space size={4} wrap>{row.capabilities.length ? row.capabilities.map((capability) => <Tag key={capability}>{capabilityLabel(capability)}</Tag>) : '-'}</Space> },
              { title: '状态', width: 154, render: (_, row: Model) => <Space size={4} wrap><Tag color={row.enabled ? 'green' : 'default'}>{row.enabled ? '启用' : '停用'}</Tag>{row.is_global_default ? <Tag color="gold">全局默认</Tag> : null}</Space> },
              { title: '健康', width: 186, render: (_, row: Model) => <HealthSummary status={row.last_test_status} latency={row.last_test_latency_ms} errorCategory={row.last_test_error_category} /> },
              {
                title: '操作', fixed: 'right', width: 142,
                render: (_, row: Model) => (
                  <Space size={2}>
                    <Tooltip title="测试模型连通性"><Button aria-label="测试模型连通性" size="small" type="text" icon={<ShieldCheck size={16} />} loading={testingModelId === row.model_id} disabled={!row.enabled || (working && testingModelId !== row.model_id)} onClick={() => void testModel(row)} /></Tooltip>
                    <Tooltip title={row.auth_type === 'api_key' ? '编辑模型' : '旧设备码配置已停用'}><Button aria-label="编辑模型" size="small" type="text" icon={<Pencil size={16} />} disabled={row.auth_type !== 'api_key'} onClick={() => openModel(row)} /></Tooltip>
                    <Tooltip title="删除模型"><Button aria-label="删除模型" size="small" type="text" danger icon={<Trash2 size={16} />} onClick={() => confirmDelete(row.model_id, row.display_name)} /></Tooltip>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </section>

      <Drawer
        title={modelDrawer === 'create' ? '新建托管模型' : '编辑托管模型'}
        width={460}
        open={Boolean(modelDrawer)}
        onClose={() => setModelDrawer(null)}
        extra={<Button type="primary" loading={working} onClick={() => modelForm.submit()}>保存</Button>}
      >
        <Form form={modelForm} layout="vertical" preserve={false} onFinish={(values) => void saveModel(values)}>
          <Form.Item name="auth_type" label="认证方式" rules={[{ required: true }]}>
            <Select
              disabled={modelDrawer !== 'create'}
              options={[
                { value: 'api_key', label: 'API Key' },
              ]}
            />
          </Form.Item>
          <Form.Item name="provider_name" label="模型供应商" rules={[{ required: true, message: '请输入模型供应商名称' }]}><Input placeholder="例如 OpenAI 兼容网关" /></Form.Item>
          <>
            <Form.Item name="endpoint" label="接口基础地址" rules={[{ required: true, type: 'url', message: '请输入有效的 HTTP(S) 地址' }]}><Input placeholder="https://api.example.com/v1" /></Form.Item>
            <Form.Item name="api_key" label={modelDrawer === 'create' ? 'API Key' : '轮换 API Key'} rules={modelDrawer === 'create' ? [{ required: true, message: '请输入 API Key' }] : undefined} extra={modelDrawer === 'create' ? '密钥只加密保存在该模型配置中。' : '留空保留当前密钥；输入新值后立即轮换。'}><Input.Password autoComplete="new-password" prefix={<KeyRound size={16} />} /></Form.Item>
            <Form.Item name="upstream_model_id" label="上游模型 ID" rules={[{ required: true, message: '请输入上游模型 ID' }]}><Input placeholder="例如 gpt-4.1-mini" /></Form.Item>
          </>
          <Form.Item name="display_name" label="客户显示名称" rules={[{ required: true, message: '请输入客户显示名称' }]}><Input placeholder="例如 事件分析模型" /></Form.Item>
          <Form.Item name="capabilities" label="能力"><Checkbox.Group options={capabilityOptions} /></Form.Item>
          <Form.Item name="enabled" label="启用状态" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
          {modelDrawer !== 'create' ? <Form.Item name="is_global_default" label="全局默认" valuePropName="checked" extra="仅通过健康测试的启用模型可设为全局默认。"><Switch checkedChildren="默认" unCheckedChildren="非默认" /></Form.Item> : null}
        </Form>
      </Drawer>
    </div>
  );
}

export function LicenseModelAccess({ licenseId }: { licenseId: string }) {
  const [routes, setRoutes] = useState<Route[]>([]);
  const [assigned, setAssigned] = useState<LicenseRoute[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [defaultId, setDefaultId] = useState<string | undefined>();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [allRoutes, assignments] = await Promise.all([
        fetchItems<Route>('/api/cloud/ai/routes'),
        fetchItems<LicenseRoute>(`/api/cloud/licenses/${licenseId}/ai-routes`),
      ]);
      setRoutes(allRoutes);
      setAssigned(assignments);
      setSelectedIds(assignments.map((item) => item.route_id));
      setDefaultId(assignments.find((item) => item.is_default)?.route_id);
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, [licenseId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const assignedById = useMemo(() => new Map(assigned.map((item) => [item.route_id, item])), [assigned]);
  const selectedRoutes = routes.filter((route) => selectedIds.includes(route.route_id));
  const usableRoutes = selectedRoutes.filter((route) => route.enabled && route.targets.some((target) => target.available));
  const selectedRoutesAreUsable = selectedIds.length > 0
    && selectedRoutes.length === selectedIds.length
    && selectedRoutes.every((route) => route.enabled && route.targets.some((target) => target.available));
  const canSave = selectedRoutesAreUsable && Boolean(defaultId) && usableRoutes.some((route) => route.route_id === defaultId);

  useEffect(() => {
    if (defaultId && !usableRoutes.some((route) => route.route_id === defaultId)) setDefaultId(undefined);
  }, [defaultId, usableRoutes]);

  async function save() {
    if (!selectedIds.length) {
      setError('请至少授权一个模型路由。');
      return;
    }
    if (!defaultId) {
      setError('请从可用模型路由中选择一个默认路由。');
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await apiJson(`/api/cloud/licenses/${licenseId}/ai-routes`, jsonRequest('PUT', { route_ids: selectedIds, default_route_id: defaultId }));
      setNotice('许可证模型路由授权已更新');
      await refresh();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="license-model-access">
      {error ? <Alert className="top-alert" type="warning" showIcon closable message="模型路由授权提示" description={error} onClose={() => setError(null)} /> : null}
      {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
      <Typography.Paragraph type="secondary">为许可证配置允许使用的模型路由和唯一默认路由。真实模型与上游密钥只在云端模型网关维护。</Typography.Paragraph>
      <Select
        mode="multiple"
        allowClear
        loading={loading}
        value={selectedIds}
        onChange={(value) => setSelectedIds(value)}
        placeholder="选择允许客户使用的模型路由"
        className="full-width"
        options={routes.map((route) => {
          const assignment = assignedById.get(route.route_id);
          const usable = route.enabled && route.targets.some((target) => target.available);
          return {
            value: route.route_id,
            label: `${route.name} | ${route.targets.length} 个模型目标${assignment?.is_default ? ' | 当前默认' : ''}`,
            disabled: !usable,
            title: usable ? '可作为默认路由' : '路由没有可用的健康模型',
          };
        })}
      />
      <div className="license-model-summary">
        {selectedRoutes.length ? selectedRoutes.map((route) => (
          <div className="license-model-row" key={route.route_id}><div><strong>{route.name}</strong><span>{route.targets.length ? route.targets.map((target) => `${target.priority}. ${target.model_name}`).join('，') : '尚未配置模型目标'}</span></div><Tag color={route.enabled && route.targets.some((target) => target.available) ? 'green' : 'default'}>{route.enabled && route.targets.some((target) => target.available) ? '可用' : '不可用'}</Tag></div>
        )) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚未选择模型路由" />}
      </div>
      <Typography.Text className="license-model-label">默认模型路由</Typography.Text>
      <Select
        value={defaultId}
        onChange={setDefaultId}
        loading={loading}
        placeholder="选择一个可用的默认模型路由"
        className="full-width"
        options={usableRoutes.map((route) => ({ value: route.route_id, label: route.name }))}
      />
      {!canSave ? <Typography.Text type="warning">请选择已启用且包含健康模型的默认路由后保存。</Typography.Text> : null}
      <div className="license-model-actions"><Button icon={<RefreshCcw size={16} />} onClick={() => void refresh()}>刷新</Button><Button type="primary" loading={saving} disabled={saving || !canSave} onClick={() => void save()}>保存授权</Button></div>
    </div>
  );
}

function HealthSummary({ status, latency, errorCategory }: { status: string | null; latency: number | null; errorCategory: string | null }) {
  if (status === 'healthy') return <span className="health-summary health-ok"><CheckCircle2 size={15} />正常{latency !== null ? ` ${latency}ms` : ''}</span>;
  if (status === 'failed') return <span className="health-summary health-failed"><XCircle size={15} />失败：{testErrorLabel(errorCategory)}</span>;
  return <span className="health-summary health-unknown"><CircleAlert size={15} />未测试</span>;
}

function testErrorLabel(value: string | null) {
  const labels: Record<string, string> = {
    provider_request_failed: '上游模型请求失败',
  };
  return value ? labels[value] ?? '模型调用失败' : '模型调用失败';
}

function capabilityLabel(value: string) {
  return capabilityOptions.find((item) => item.value === value)?.label ?? value;
}


async function fetchItems<T>(url: string): Promise<T[]> {
  return (await apiJson<{ items: T[] }>(url)).items;
}

async function apiJson<T = unknown>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = `请求失败：${response.status}`;
    try {
      const body = await response.json() as { detail?: unknown };
      detail = String(body.detail || detail);
    } catch {
      // Keep status-based detail when no safe server detail is available.
    }
    if (response.status === 401) window.dispatchEvent(new Event('smartops-auth-expired'));
    throw new Error(detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function jsonRequest(method: string, body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function errorMessage(reason: unknown) {
  return reason instanceof Error ? reason.message : '操作失败，请稍后重试。';
}
