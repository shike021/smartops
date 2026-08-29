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
import { CheckCircle2, CircleAlert, Copy, ExternalLink, KeyRound, LogIn, LogOut, Pencil, Plus, RefreshCcw, ShieldCheck, Trash2, XCircle } from 'lucide-react';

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

type ChatGPTAuthStatus = {
  status: 'signed_out' | 'pending' | 'authenticated' | 'failed' | 'unavailable';
  runtime_available: boolean;
  plan_type: string | null;
  restart_requires_login: boolean;
  verification_url?: string;
  user_code?: string;
};

type CodexModelOption = {
  model_id: string;
  display_name: string;
  description: string;
  is_default: boolean;
  default_reasoning_effort: string | null;
  reasoning_efforts: Array<{ value: string; label: string }>;
  default_service_tier: string | null;
  service_tiers: Array<{ value: string; label: string; description: string }>;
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

type ModelValues = { provider_name: string; auth_type: 'api_key' | 'chatgpt_device_code'; endpoint?: string; api_key?: string; upstream_model_id: string; reasoning_effort?: string; service_tier?: string; display_name: string; capabilities: string[]; enabled: boolean; is_global_default?: boolean };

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
  const [chatgptAuth, setChatgptAuth] = useState<ChatGPTAuthStatus | null>(null);
  const [deviceChallenge, setDeviceChallenge] = useState<ChatGPTAuthStatus | null>(null);
  const [codexModels, setCodexModels] = useState<CodexModelOption[]>([]);
  const [codexModelsLoading, setCodexModelsLoading] = useState(false);
  const [modelForm] = Form.useForm<ModelValues>();
  const authType = Form.useWatch('auth_type', modelForm) ?? 'api_key';
  const upstreamModelId = Form.useWatch('upstream_model_id', modelForm);
  const selectedCodexModel = useMemo(
    () => codexModels.find((model) => model.model_id === upstreamModelId),
    [codexModels, upstreamModelId],
  );

  const refresh = useCallback(async (options: { preserveError?: boolean } = {}) => {
    setLoading(true);
    try {
      const [modelItems, authStatus] = await Promise.all([
        fetchItems<Model>('/api/cloud/ai/models'),
        apiJson<ChatGPTAuthStatus>('/api/cloud/ai/chatgpt/status'),
      ]);
      setModels(modelItems);
      setChatgptAuth(authStatus);
      if (!options.preserveError) setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (chatgptAuth?.status !== 'authenticated') {
      setCodexModels([]);
      return undefined;
    }
    let cancelled = false;
    setCodexModelsLoading(true);
    apiJson<{ items: CodexModelOption[] }>('/api/cloud/ai/chatgpt/models')
      .then((result) => { if (!cancelled) setCodexModels(result.items); })
      .catch((reason) => { if (!cancelled) setError(`获取 ChatGPT 模型目录失败：${errorMessage(reason)}`); })
      .finally(() => { if (!cancelled) setCodexModelsLoading(false); });
    return () => { cancelled = true; };
  }, [chatgptAuth?.status]);
  useEffect(() => {
    if (chatgptAuth?.status !== 'pending') return undefined;
    const timer = window.setInterval(async () => {
      try {
        const next = await apiJson<ChatGPTAuthStatus>('/api/cloud/ai/chatgpt/status');
        setChatgptAuth(next);
        if (next.status === 'authenticated') {
          setDeviceChallenge(null);
          setNotice('ChatGPT 网页验证登录已完成');
        }
      } catch (reason) {
        setError(errorMessage(reason));
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [chatgptAuth?.status]);

  function openModel(value: Model | 'create') {
    setModelDrawer(value);
    modelForm.resetFields();
    if (value !== 'create') {
      modelForm.setFieldsValue({
        provider_name: value.provider_name,
        auth_type: value.auth_type,
        endpoint: value.endpoint,
        upstream_model_id: value.upstream_model_id,
        reasoning_effort: value.reasoning_effort ?? undefined,
        service_tier: value.service_tier ?? undefined,
        display_name: value.display_name,
        capabilities: value.capabilities,
        enabled: value.enabled,
        is_global_default: value.is_global_default,
      });
    } else {
      modelForm.setFieldsValue({ auth_type: 'api_key', capabilities: ['analysis'], enabled: true });
    }
  }

  function selectCodexModel(modelId: string) {
    const selected = codexModels.find((model) => model.model_id === modelId);
    modelForm.setFieldsValue({
      upstream_model_id: modelId,
      provider_name: 'OpenAI',
      display_name: selected?.display_name ?? modelId,
      reasoning_effort: selected?.default_reasoning_effort ?? undefined,
      service_tier: selected?.default_service_tier ?? undefined,
    });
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
      adapter_type: values.auth_type === 'chatgpt_device_code' ? 'codex_app_server' : 'openai_compatible',
    };
    if (values.auth_type === 'chatgpt_device_code') {
      delete payload.endpoint;
      delete payload.api_key;
    }
    if (!payload.api_key) delete payload.api_key;
    const saved = await mutate(isCreate ? '模型已创建' : '模型已更新', () => (
      isCreate
        ? apiJson('/api/cloud/ai/models', jsonRequest('POST', payload))
        : apiJson(`/api/cloud/ai/models/${(modelDrawer as Model).model_id}`, jsonRequest('PATCH', payload))
    ));
    if (saved) setModelDrawer(null);
  }

  async function startDeviceLogin() {
    setWorking(true);
    setError(null);
    try {
      const challenge = await apiJson<ChatGPTAuthStatus>('/api/cloud/ai/chatgpt/device-login', { method: 'POST' });
      setChatgptAuth(challenge);
      setDeviceChallenge(challenge);
      if (challenge.verification_url) window.open(challenge.verification_url, '_blank', 'noopener,noreferrer');
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setWorking(false);
    }
  }

  async function logoutDeviceLogin() {
    await mutate('ChatGPT 网页验证登录已退出', async () => {
      const next = await apiJson<ChatGPTAuthStatus>('/api/cloud/ai/chatgpt/logout', { method: 'POST' });
      setChatgptAuth(next);
      setDeviceChallenge(null);
    });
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
        <Alert
          className="top-alert"
          type="warning"
          showIcon
          message="测试兼容模式"
          description="该登录仅供测试 Cloud 托管分析链路；正式环境请使用 API Key Responses 中转。此模式不会把网页登录凭据下发到本地中心。"
        />
        <Card title="ChatGPT 网页验证（设备码）" size="small" extra={<ChatGPTAuthTag status={chatgptAuth?.status} />}>
          <Typography.Paragraph type="secondary">
            登录后，Cloud 通过 Codex App Server 使用 ChatGPT 订阅模型；本地管理中心仍调用原有 Cloud 托管 AI 接口。认证凭据仅保存在 Cloud 容器的临时目录，容器重启后需重新登录。
          </Typography.Paragraph>
          {deviceChallenge?.verification_url && deviceChallenge.user_code ? (
            <Alert
              type="info"
              showIcon
              message="请在浏览器完成验证"
              description={(
                <Space direction="vertical">
                  <Typography.Text>验证码：<Typography.Text code copyable>{deviceChallenge.user_code}</Typography.Text></Typography.Text>
                  <Space wrap>
                    <Button icon={<ExternalLink size={16} />} onClick={() => window.open(deviceChallenge.verification_url, '_blank', 'noopener,noreferrer')}>打开验证页面</Button>
                    <Button icon={<Copy size={16} />} onClick={() => void navigator.clipboard.writeText(deviceChallenge.user_code ?? '')}>复制验证码</Button>
                  </Space>
                </Space>
              )}
            />
          ) : null}
          <Space wrap style={{ marginTop: deviceChallenge ? 12 : 0 }}>
            {chatgptAuth?.status === 'authenticated'
              ? <Button danger icon={<LogOut size={16} />} loading={working} onClick={() => void logoutDeviceLogin()}>退出 ChatGPT 登录</Button>
              : <Button type="primary" icon={<LogIn size={16} />} loading={working} disabled={chatgptAuth?.runtime_available === false} onClick={() => void startDeviceLogin()}>开始网页验证登录</Button>}
            {chatgptAuth?.plan_type ? <Typography.Text type="secondary">订阅类型：{chatgptAuth.plan_type}</Typography.Text> : null}
          </Space>
        </Card>
      </section>

      <section className="model-panel">
        <Card title="托管模型" size="small" loading={loading} extra={<Typography.Text type="secondary">支持 API Key 与 ChatGPT 网页验证</Typography.Text>}>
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
              { title: '认证方式', width: 170, render: (_, row: Model) => row.auth_type === 'chatgpt_device_code' ? 'ChatGPT 网页验证' : 'API Key' },
              { title: '接口地址', dataIndex: 'endpoint', width: 190, ellipsis: true, render: (value: string, row: Model) => row.auth_type === 'chatgpt_device_code' ? '-' : value },
              { title: '上游模型 ID', dataIndex: 'upstream_model_id', width: 170, ellipsis: true },
              { title: '推理强度', width: 112, render: (_, row: Model) => row.auth_type === 'chatgpt_device_code' ? reasoningEffortLabel(row.reasoning_effort) : '-' },
              { title: '速度档位', width: 112, render: (_, row: Model) => row.auth_type === 'chatgpt_device_code' ? serviceTierLabel(row.service_tier) : '-' },
              { title: '能力', width: 190, render: (_, row: Model) => <Space size={4} wrap>{row.capabilities.length ? row.capabilities.map((capability) => <Tag key={capability}>{capabilityLabel(capability)}</Tag>) : '-'}</Space> },
              { title: '状态', width: 154, render: (_, row: Model) => <Space size={4} wrap><Tag color={row.enabled ? 'green' : 'default'}>{row.enabled ? '启用' : '停用'}</Tag>{row.is_global_default ? <Tag color="gold">全局默认</Tag> : null}</Space> },
              { title: '健康', width: 186, render: (_, row: Model) => <HealthSummary status={row.last_test_status} latency={row.last_test_latency_ms} errorCategory={row.last_test_error_category} /> },
              {
                title: '操作', fixed: 'right', width: 142,
                render: (_, row: Model) => (
                  <Space size={2}>
                    <Tooltip title="测试模型连通性"><Button aria-label="测试模型连通性" size="small" type="text" icon={<ShieldCheck size={16} />} loading={testingModelId === row.model_id} disabled={!row.enabled || (working && testingModelId !== row.model_id)} onClick={() => void testModel(row)} /></Tooltip>
                    <Tooltip title="编辑模型"><Button aria-label="编辑模型" size="small" type="text" icon={<Pencil size={16} />} onClick={() => openModel(row)} /></Tooltip>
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
                { value: 'chatgpt_device_code', label: 'ChatGPT 网页验证（设备码）' },
              ]}
            />
          </Form.Item>
          <Form.Item name="provider_name" label="模型供应商" rules={[{ required: true, message: '请输入模型供应商名称' }]}><Input placeholder="例如 OpenAI 兼容网关" /></Form.Item>
          {authType === 'api_key' ? <>
            <Form.Item name="endpoint" label="接口基础地址" rules={[{ required: true, type: 'url', message: '请输入有效的 HTTP(S) 地址' }]}><Input placeholder="https://api.example.com/v1" /></Form.Item>
            <Form.Item name="api_key" label={modelDrawer === 'create' ? 'API Key' : '轮换 API Key'} rules={modelDrawer === 'create' ? [{ required: true, message: '请输入 API Key' }] : undefined} extra={modelDrawer === 'create' ? '密钥只加密保存在该模型配置中。' : '留空保留当前密钥；输入新值后立即轮换。'}><Input.Password autoComplete="new-password" prefix={<KeyRound size={16} />} /></Form.Item>
            <Form.Item name="upstream_model_id" label="上游模型 ID" rules={[{ required: true, message: '请输入上游模型 ID' }]}><Input placeholder="例如 gpt-4.1-mini" /></Form.Item>
          </> : <>
            <Alert type="info" showIcon message="该模型使用上方 ChatGPT 网页验证会话，不需要接口地址或 API Key。" style={{ marginBottom: 16 }} />
            <Form.Item name="upstream_model_id" label="上游模型 ID" rules={[{ required: true, message: '请选择上游模型' }]} extra={chatgptAuth?.status === 'authenticated' ? '模型目录由当前 ChatGPT 登录会话直接返回。' : '请先完成上方 ChatGPT 网页验证登录。'}>
              <Select
                showSearch
                optionFilterProp="label"
                loading={codexModelsLoading}
                disabled={chatgptAuth?.status !== 'authenticated'}
                placeholder="选择当前账号可用的模型"
                options={codexModelSelectOptions(codexModels, modelDrawer)}
                onChange={selectCodexModel}
              />
            </Form.Item>
            <Form.Item name="reasoning_effort" label="推理强度" extra="控制模型思考深度；这不是实测响应速度。">
              <Select
                allowClear
                placeholder={selectedCodexModel?.default_reasoning_effort ? `使用模型默认值（${reasoningEffortLabel(selectedCodexModel.default_reasoning_effort)}）` : '使用模型默认值'}
                options={reasoningEffortOptions(selectedCodexModel, modelDrawer)}
              />
            </Form.Item>
            <Form.Item name="service_tier" label="服务速度档位" extra="由当前模型目录提供；留空使用服务默认档位。">
              <Select
                allowClear
                placeholder={selectedCodexModel?.default_service_tier ? `使用服务默认值（${serviceTierLabel(selectedCodexModel.default_service_tier)}）` : '使用服务默认值'}
                options={serviceTierOptions(selectedCodexModel, modelDrawer)}
              />
            </Form.Item>
          </>}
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
    codex_protocol_error: 'Codex 协议不兼容',
    codex_request_failed: 'Codex 运行时请求失败',
    codex_runtime_error: 'Codex 运行时错误',
    provider_request_failed: '上游模型请求失败',
  };
  return value ? labels[value] ?? '模型调用失败' : '模型调用失败';
}

function ChatGPTAuthTag({ status }: { status?: ChatGPTAuthStatus['status'] }) {
  if (status === 'authenticated') return <Tag color="green">已登录</Tag>;
  if (status === 'pending') return <Tag color="processing">等待验证</Tag>;
  if (status === 'failed') return <Tag color="red">验证失败</Tag>;
  if (status === 'unavailable') return <Tag color="default">运行时不可用</Tag>;
  return <Tag>未登录</Tag>;
}

function capabilityLabel(value: string) {
  return capabilityOptions.find((item) => item.value === value)?.label ?? value;
}

function codexModelSelectOptions(models: CodexModelOption[], drawer: Model | 'create' | null) {
  const options = models.map((model) => ({
    value: model.model_id,
    label: `${model.display_name}（${model.model_id}）${model.is_default ? ' · 默认' : ''}`,
  }));
  if (drawer && drawer !== 'create' && drawer.auth_type === 'chatgpt_device_code' && !models.some((model) => model.model_id === drawer.upstream_model_id)) {
    options.unshift({ value: drawer.upstream_model_id, label: `${drawer.display_name}（${drawer.upstream_model_id}） · 当前配置` });
  }
  return options;
}

function reasoningEffortOptions(model: CodexModelOption | undefined, drawer: Model | 'create' | null) {
  const values = model?.reasoning_efforts.map((option) => option.value) ?? [];
  if (drawer && drawer !== 'create' && drawer.reasoning_effort && !values.includes(drawer.reasoning_effort)) values.unshift(drawer.reasoning_effort);
  return values.map((value) => ({ value, label: reasoningEffortLabel(value) }));
}

function serviceTierOptions(model: CodexModelOption | undefined, drawer: Model | 'create' | null) {
  const values = model?.service_tiers.map((option) => option.value) ?? [];
  if (drawer && drawer !== 'create' && drawer.service_tier && !values.includes(drawer.service_tier)) values.unshift(drawer.service_tier);
  return values.map((value) => ({ value, label: serviceTierLabel(value) }));
}

function reasoningEffortLabel(value: string | null) {
  if (!value) return '模型默认';
  const labels: Record<string, string> = {
    none: '不启用推理',
    minimal: '极低',
    low: '低',
    medium: '中',
    high: '高',
    xhigh: '超高',
    max: '最大',
    ultra: '极致',
  };
  return labels[value] ? `${labels[value]}（${value}）` : value;
}

function serviceTierLabel(value: string | null) {
  if (!value) return '服务默认';
  const labels: Record<string, string> = {
    default: '标准',
    standard: '标准',
    fast: '快速',
    priority: '优先',
    flex: '灵活',
  };
  return labels[value] ? `${labels[value]}（${value}）` : value;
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
