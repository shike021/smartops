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
import { CheckCircle2, CircleAlert, KeyRound, Pencil, Plus, RefreshCcw, ShieldCheck, Trash2, Upload, XCircle } from 'lucide-react';

type Provider = {
  provider_id: string;
  name: string;
  endpoint: string;
  enabled: boolean;
  api_key_configured: boolean;
  last_tested_at: string | null;
  last_test_status: string | null;
  last_test_latency_ms: number | null;
  last_test_error_category: string | null;
};

type Model = {
  model_id: string;
  provider_id: string;
  upstream_model_id: string;
  display_name: string;
  capabilities: string[];
  enabled: boolean;
  is_global_default: boolean;
  last_tested_at: string | null;
  last_test_status: string | null;
  last_test_latency_ms: number | null;
  last_test_error_category: string | null;
};

type LicenseModel = {
  model_id: string;
  alias: string;
  capabilities: string[];
  health: string | null;
  available: boolean;
  is_default: boolean;
};

type ProviderValues = { name: string; endpoint: string; enabled: boolean; api_key?: string };
type ModelValues = { provider_id: string; upstream_model_id: string; display_name: string; capabilities: string[]; enabled: boolean; is_global_default?: boolean };

const capabilityOptions = [
  { value: 'analysis', label: '分析' },
  { value: 'incident_triage', label: '事件分诊' },
  { value: 'reporting', label: '报告' },
];

export function ModelManagement() {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [providerDrawer, setProviderDrawer] = useState<Provider | 'create' | null>(null);
  const [modelDrawer, setModelDrawer] = useState<Model | 'create' | null>(null);
  const [providerForm] = Form.useForm<ProviderValues>();
  const [modelForm] = Form.useForm<ModelValues>();

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [providerItems, modelItems] = await Promise.all([
        fetchItems<Provider>('/api/cloud/ai/providers'),
        fetchItems<Model>('/api/cloud/ai/models'),
      ]);
      setProviders(providerItems);
      setModels(modelItems);
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const providerNames = useMemo(() => new Map(providers.map((provider) => [provider.provider_id, provider.name])), [providers]);
  const providerById = useMemo(() => new Map(providers.map((provider) => [provider.provider_id, provider])), [providers]);

  function openProvider(value: Provider | 'create') {
    setProviderDrawer(value);
    providerForm.resetFields();
    if (value !== 'create') {
      providerForm.setFieldsValue({ name: value.name, endpoint: value.endpoint, enabled: value.enabled });
    } else {
      providerForm.setFieldsValue({ enabled: true });
    }
  }

  function openModel(value: Model | 'create') {
    setModelDrawer(value);
    modelForm.resetFields();
    if (value !== 'create') {
      modelForm.setFieldsValue({
        provider_id: value.provider_id,
        upstream_model_id: value.upstream_model_id,
        display_name: value.display_name,
        capabilities: value.capabilities,
        enabled: value.enabled,
        is_global_default: value.is_global_default,
      });
    } else {
      modelForm.setFieldsValue({ capabilities: ['analysis'], enabled: true });
    }
  }

  async function mutate(successMessage: string, action: () => Promise<unknown>) {
    setWorking(true);
    setError(null);
    try {
      await action();
      setNotice(successMessage);
      await refresh();
      return true;
    } catch (reason) {
      setError(errorMessage(reason));
      return false;
    } finally {
      setWorking(false);
    }
  }

  async function saveProvider(values: ProviderValues) {
    const isCreate = providerDrawer === 'create';
    const payload = { ...values };
    if (!payload.api_key) delete payload.api_key;
    const saved = await mutate(isCreate ? '供应商已创建' : '供应商已更新', () => (
      isCreate
        ? apiJson('/api/cloud/ai/providers', jsonRequest('POST', values))
        : apiJson(`/api/cloud/ai/providers/${(providerDrawer as Provider).provider_id}`, jsonRequest('PATCH', payload))
    ));
    if (saved) setProviderDrawer(null);
  }

  async function saveModel(values: ModelValues) {
    const isCreate = modelDrawer === 'create';
    const saved = await mutate(isCreate ? '模型已创建' : '模型已更新', () => (
      isCreate
        ? apiJson('/api/cloud/ai/models', jsonRequest('POST', {
          provider_id: values.provider_id,
          upstream_model_id: values.upstream_model_id,
          display_name: values.display_name,
          capabilities: values.capabilities,
          enabled: values.enabled,
        }))
        : apiJson(`/api/cloud/ai/models/${(modelDrawer as Model).model_id}`, jsonRequest('PATCH', {
          display_name: values.display_name,
          capabilities: values.capabilities,
          enabled: values.enabled,
          is_global_default: values.is_global_default,
        }))
    ));
    if (saved) setModelDrawer(null);
  }

  function confirmDelete(kind: 'provider' | 'model', id: string, name: string) {
    Modal.confirm({
      title: `删除${kind === 'provider' ? '供应商' : '模型'}`,
      content: `将删除“${name}”。有关联模型、许可证授权或默认配置时，系统会拒绝删除。`,
      okText: '删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: () => mutate(`${kind === 'provider' ? '供应商' : '模型'}已删除`, () => apiJson(`/api/cloud/ai/${kind === 'provider' ? 'providers' : 'models'}/${id}`, { method: 'DELETE' })),
    });
  }

  async function testProvider(provider: Provider) {
    const candidate = models.find((model) => model.provider_id === provider.provider_id && model.enabled);
    if (!candidate) {
      setError('请先为供应商创建一个启用模型，再执行连通性测试。');
      return;
    }
    await mutate('连通性测试已完成', () => apiJson(`/api/cloud/ai/providers/${provider.provider_id}/test`, jsonRequest('POST', { model_id: candidate.model_id })));
  }

  return (
    <div className="model-management">
      {error ? <Alert className="top-alert" type="warning" showIcon closable message="模型管理提示" description={error} onClose={() => setError(null)} /> : null}
      {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
      <div className="model-page-actions">
        <Space wrap>
          <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={() => void refresh()}>刷新</Button>
          <Button type="primary" icon={<Plus size={16} />} onClick={() => openProvider('create')}>新建供应商</Button>
          <Button type="primary" icon={<Plus size={16} />} disabled={!providers.some((provider) => provider.enabled)} onClick={() => openModel('create')}>新建模型</Button>
        </Space>
      </div>

      <section className="model-panel">
        <Card title="AI 供应商" size="small" loading={loading} extra={<Typography.Text type="secondary">密钥仅在创建或轮换时输入</Typography.Text>}>
          <Table
            rowKey="provider_id"
            size="small"
            pagination={false}
            scroll={{ x: 940 }}
            dataSource={providers}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无供应商" /> }}
            columns={[
              { title: '供应商', dataIndex: 'name', width: 160 },
              { title: '接口地址', dataIndex: 'endpoint', ellipsis: true, width: 220 },
              { title: '状态', width: 92, render: (_, row: Provider) => <Tag color={row.enabled ? 'green' : 'default'}>{row.enabled ? '启用' : '停用'}</Tag> },
              { title: '密钥', width: 92, render: (_, row: Provider) => <Tag color={row.api_key_configured ? 'cyan' : 'default'}>{row.api_key_configured ? '已配置' : '未配置'}</Tag> },
              { title: '最近测试', width: 190, render: (_, row: Provider) => <HealthSummary status={row.last_test_status} latency={row.last_test_latency_ms} errorCategory={row.last_test_error_category} /> },
              {
                title: '操作', fixed: 'right', width: 170,
                render: (_, row: Provider) => (
                  <Space size={2}>
                    <Tooltip title="测试连通性"><Button aria-label="测试连通性" size="small" type="text" icon={<ShieldCheck size={16} />} loading={working} disabled={!row.enabled} onClick={() => void testProvider(row)} /></Tooltip>
                    <Tooltip title="编辑供应商"><Button aria-label="编辑供应商" size="small" type="text" icon={<Pencil size={16} />} onClick={() => openProvider(row)} /></Tooltip>
                    <Tooltip title="删除供应商"><Button aria-label="删除供应商" size="small" type="text" danger icon={<Trash2 size={16} />} onClick={() => confirmDelete('provider', row.provider_id, row.name)} /></Tooltip>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </section>

      <section className="model-panel">
        <Card title="托管模型" size="small" loading={loading}>
          <Table
            rowKey="model_id"
            size="small"
            pagination={false}
            scroll={{ x: 1120 }}
            dataSource={models}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无托管模型" /> }}
            columns={[
              { title: '显示名称', dataIndex: 'display_name', width: 145 },
              { title: '供应商', width: 130, render: (_, row: Model) => providerNames.get(row.provider_id) ?? row.provider_id },
              { title: '上游模型 ID', dataIndex: 'upstream_model_id', width: 170, ellipsis: true },
              { title: '能力', width: 190, render: (_, row: Model) => <Space size={4} wrap>{row.capabilities.length ? row.capabilities.map((capability) => <Tag key={capability}>{capabilityLabel(capability)}</Tag>) : '-'}</Space> },
              { title: '状态', width: 154, render: (_, row: Model) => <Space size={4} wrap><Tag color={row.enabled ? 'green' : 'default'}>{row.enabled ? '启用' : '停用'}</Tag>{row.is_global_default ? <Tag color="gold">全局默认</Tag> : null}</Space> },
              { title: '健康', width: 186, render: (_, row: Model) => <HealthSummary status={row.last_test_status} latency={row.last_test_latency_ms} errorCategory={row.last_test_error_category} /> },
              {
                title: '操作', fixed: 'right', width: 106,
                render: (_, row: Model) => (
                  <Space size={2}>
                    <Tooltip title="编辑模型"><Button aria-label="编辑模型" size="small" type="text" icon={<Pencil size={16} />} onClick={() => openModel(row)} /></Tooltip>
                    <Tooltip title="删除模型"><Button aria-label="删除模型" size="small" type="text" danger icon={<Trash2 size={16} />} onClick={() => confirmDelete('model', row.model_id, row.display_name)} /></Tooltip>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </section>

      <Drawer
        title={providerDrawer === 'create' ? '新建 AI 供应商' : '编辑 AI 供应商'}
        width={440}
        open={Boolean(providerDrawer)}
        onClose={() => setProviderDrawer(null)}
        extra={<Button type="primary" loading={working} onClick={() => providerForm.submit()}>保存</Button>}
      >
        <Form form={providerForm} layout="vertical" preserve={false} onFinish={(values) => void saveProvider(values)}>
          <Form.Item name="name" label="供应商名称" rules={[{ required: true, message: '请输入供应商名称' }]}><Input placeholder="例如 OpenAI 兼容网关" /></Form.Item>
          <Form.Item name="endpoint" label="接口基础地址" rules={[{ required: true, type: 'url', message: '请输入有效的 HTTP(S) 地址' }]}><Input placeholder="https://api.example.com/v1" /></Form.Item>
          <Form.Item name="enabled" label="启用状态" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
          <Form.Item name="api_key" label={providerDrawer === 'create' ? 'API Key' : '轮换 API Key'} rules={providerDrawer === 'create' ? [{ required: true, message: '请输入 API Key' }] : undefined} extra={providerDrawer === 'create' ? '密钥不会在列表或编辑表单中显示。' : '留空则保留当前密钥；输入新值后将立即轮换。'}>
            <Input.Password autoComplete="new-password" prefix={<KeyRound size={16} />} placeholder={providerDrawer === 'create' ? '请输入供应商 API Key' : '输入新 Key 以轮换'} />
          </Form.Item>
        </Form>
      </Drawer>

      <Drawer
        title={modelDrawer === 'create' ? '新建托管模型' : '编辑托管模型'}
        width={460}
        open={Boolean(modelDrawer)}
        onClose={() => setModelDrawer(null)}
        extra={<Button type="primary" loading={working} onClick={() => modelForm.submit()}>保存</Button>}
      >
        <Form form={modelForm} layout="vertical" preserve={false} onFinish={(values) => void saveModel(values)}>
          <Form.Item name="provider_id" label="供应商" rules={[{ required: true, message: '请选择供应商' }]}><Select disabled={modelDrawer !== 'create'} options={providers.filter((provider) => provider.enabled).map((provider) => ({ value: provider.provider_id, label: provider.name }))} /></Form.Item>
          <Form.Item name="upstream_model_id" label="上游模型 ID" rules={[{ required: true, message: '请输入上游模型 ID' }]}><Input disabled={modelDrawer !== 'create'} placeholder="例如 gpt-4.1-mini" /></Form.Item>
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
  const [models, setModels] = useState<Model[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [assigned, setAssigned] = useState<LicenseModel[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [defaultId, setDefaultId] = useState<string | undefined>();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [allModels, allProviders, assignments] = await Promise.all([
        fetchItems<Model>('/api/cloud/ai/models'),
        fetchItems<Provider>('/api/cloud/ai/providers'),
        fetchItems<LicenseModel>(`/api/cloud/licenses/${licenseId}/models`),
      ]);
      setModels(allModels);
      setProviders(allProviders);
      setAssigned(assignments);
      setSelectedIds(assignments.map((item) => item.model_id));
      setDefaultId(assignments.find((item) => item.is_default)?.model_id);
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, [licenseId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const providerById = useMemo(() => new Map(providers.map((provider) => [provider.provider_id, provider])), [providers]);
  const assignedById = useMemo(() => new Map(assigned.map((item) => [item.model_id, item])), [assigned]);
  const selectedModels = models.filter((model) => selectedIds.includes(model.model_id));
  const usableModels = selectedModels.filter((model) => isUsable(model, providerById.get(model.provider_id)));
  const selectedModelsAreUsable = selectedIds.length > 0
    && selectedModels.length === selectedIds.length
    && selectedModels.every((model) => isUsable(model, providerById.get(model.provider_id)));
  const canSave = selectedModelsAreUsable && Boolean(defaultId) && usableModels.some((model) => model.model_id === defaultId);

  useEffect(() => {
    if (defaultId && !usableModels.some((model) => model.model_id === defaultId)) setDefaultId(undefined);
  }, [defaultId, usableModels]);

  async function save() {
    if (!selectedIds.length) {
      setError('请至少授权一个模型。');
      return;
    }
    if (!defaultId) {
      setError('请从已通过健康测试且可用的模型中选择一个默认模型。');
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await apiJson(`/api/cloud/licenses/${licenseId}/models`, jsonRequest('PUT', { model_ids: selectedIds, default_model_id: defaultId }));
      setNotice('许可证模型授权已更新');
      await refresh();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="license-model-access">
      {error ? <Alert className="top-alert" type="warning" showIcon closable message="模型授权提示" description={error} onClose={() => setError(null)} /> : null}
      {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
      <Typography.Paragraph type="secondary">为该许可证配置可见模型和唯一默认模型。默认模型必须已启用且通过健康测试。</Typography.Paragraph>
      <Select
        mode="multiple"
        allowClear
        loading={loading}
        value={selectedIds}
        onChange={(value) => setSelectedIds(value)}
        placeholder="选择允许客户使用的模型"
        className="full-width"
        options={models.map((model) => {
          const provider = providerById.get(model.provider_id);
          const assignment = assignedById.get(model.model_id);
          const usable = isUsable(model, provider);
          return {
            value: model.model_id,
            label: `${model.display_name} | ${provider?.name ?? model.provider_id} | ${healthText(model.last_test_status)}${assignment?.is_default ? ' | 当前默认' : ''}`,
            disabled: !usable,
            title: usable ? '可作为默认模型' : '未通过健康测试的模型不能作为默认模型',
          };
        })}
      />
      <div className="license-model-summary">
        {selectedModels.length ? selectedModels.map((model) => {
          const provider = providerById.get(model.provider_id);
          return <div className="license-model-row" key={model.model_id}><div><strong>{model.display_name}</strong><span>{provider?.name ?? model.provider_id} · {model.capabilities.map(capabilityLabel).join('、') || '未标注能力'}</span></div><HealthSummary status={model.last_test_status} latency={model.last_test_latency_ms} errorCategory={model.last_test_error_category} /></div>;
        }) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚未选择模型" />}
      </div>
      <Typography.Text className="license-model-label">默认模型</Typography.Text>
      <Select
        value={defaultId}
        onChange={setDefaultId}
        loading={loading}
        placeholder="选择一个已通过健康测试的默认模型"
        className="full-width"
        options={usableModels.map((model) => ({ value: model.model_id, label: `${model.display_name} | ${providerById.get(model.provider_id)?.name ?? model.provider_id}` }))}
      />
      {!canSave ? <Typography.Text type="warning">请选择已通过健康测试且启用的默认模型后保存。</Typography.Text> : null}
      <div className="license-model-actions"><Button icon={<RefreshCcw size={16} />} onClick={() => void refresh()}>刷新</Button><Button type="primary" icon={<Upload size={16} />} loading={saving} disabled={saving || !canSave} onClick={() => void save()}>保存授权</Button></div>
    </div>
  );
}

function HealthSummary({ status, latency, errorCategory }: { status: string | null; latency: number | null; errorCategory: string | null }) {
  if (status === 'healthy') return <span className="health-summary health-ok"><CheckCircle2 size={15} />正常{latency !== null ? ` ${latency}ms` : ''}</span>;
  if (status === 'failed') return <span className="health-summary health-failed"><XCircle size={15} />失败{errorCategory ? `：${errorCategory}` : ''}</span>;
  return <span className="health-summary health-unknown"><CircleAlert size={15} />未测试</span>;
}

function isUsable(model: Model, provider?: Provider) {
  return model.enabled && Boolean(provider?.enabled) && model.last_test_status === 'healthy';
}

function healthText(status: string | null) {
  if (status === 'healthy') return '健康';
  if (status === 'failed') return '失败';
  return '未测试';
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
