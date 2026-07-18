import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Card, Drawer, Empty, Form, Input, InputNumber, Popconfirm, Select, Space, Switch, Table, Tag, Tooltip, Typography } from 'antd';
import { ListOrdered, Pencil, Plus, RefreshCcw, Trash2 } from 'lucide-react';

type Model = { model_id: string; display_name: string; enabled: boolean; last_test_status: string | null };
type RouteTarget = { model_id: string; model_name: string; provider_name: string; priority: number; available: boolean };
type Route = { route_id: string; name: string; workload: string; enabled: boolean; targets: RouteTarget[]; created_at: string };
type Usage = { request_id: string; license_id: string; installation_id: string; result: string; status_category: string; attempt_count: number; latency_ms: number | null; total_tokens: number | null; created_at: string };
type RouteValues = { name: string; enabled: boolean };
type TargetValue = { model_id: string; priority: number };

export function ModelGateway() {
  const [routes, setRoutes] = useState<Route[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [usage, setUsage] = useState<Usage[]>([]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [routeDrawer, setRouteDrawer] = useState<Route | 'create' | null>(null);
  const [targetRoute, setTargetRoute] = useState<Route | null>(null);
  const [targetValues, setTargetValues] = useState<TargetValue[]>([]);
  const [routeForm] = Form.useForm<RouteValues>();

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [routeResponse, modelResponse, usageResponse] = await Promise.all([
        apiJson<{ items: Route[] }>('/api/cloud/ai/routes'),
        apiJson<{ items: Model[] }>('/api/cloud/ai/models'),
        apiJson<{ items: Usage[] }>('/api/cloud/ai/usage?limit=100'),
      ]);
      setRoutes(routeResponse.items);
      setModels(modelResponse.items);
      setUsage(usageResponse.items);
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  function openRoute(value: Route | 'create') {
    setRouteDrawer(value);
    routeForm.resetFields();
    routeForm.setFieldsValue(value === 'create' ? { enabled: true } : { name: value.name, enabled: value.enabled });
  }

  function openTargets(route: Route) {
    setTargetRoute(route);
    setTargetValues(route.targets.length ? route.targets.map((target) => ({ model_id: target.model_id, priority: target.priority })) : [{ model_id: '', priority: 1 }]);
  }

  async function saveRoute(values: RouteValues) {
    setWorking(true);
    try {
      const isNew = routeDrawer === 'create';
      const url = isNew ? '/api/cloud/ai/routes' : '/api/cloud/ai/routes/' + routeDrawer?.route_id;
      await apiJson(url, jsonRequest(isNew ? 'POST' : 'PATCH', values));
      setRouteDrawer(null);
      setNotice(isNew ? '模型路由已创建，请配置主模型和备用模型。' : '模型路由已更新');
      await refresh();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setWorking(false);
    }
  }

  async function saveTargets() {
    if (!targetRoute) return;
    const targets = targetValues.filter((item) => item.model_id);
    if (!targets.length) {
      setError('请至少选择一个模型目标。');
      return;
    }
    setWorking(true);
    try {
      await apiJson('/api/cloud/ai/routes/' + targetRoute.route_id + '/targets', jsonRequest('PUT', { targets }));
      setTargetRoute(null);
      setNotice('模型路由目标已更新');
      await refresh();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setWorking(false);
    }
  }

  async function deleteRoute(route: Route) {
    setWorking(true);
    try {
      await apiJson('/api/cloud/ai/routes/' + route.route_id, { method: 'DELETE' });
      setNotice('模型路由已删除');
      await refresh();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setWorking(false);
    }
  }

  const usableModels = models.filter((model) => model.enabled && model.last_test_status === 'healthy');

  return (
    <section className="model-management">
      <div className="page-heading compact-heading">
        <div>
          <Typography.Title level={3}>模型网关</Typography.Title>
          <Typography.Paragraph type="secondary">本地中心只访问 SmartOps 云端。这里用稳定别名安排主模型和备用模型，上游密钥不会离开云端。</Typography.Paragraph>
        </div>
        <Space wrap>
          <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={() => void refresh()}>刷新</Button>
          <Button type="primary" icon={<Plus size={16} />} onClick={() => openRoute('create')}>新增模型路由</Button>
        </Space>
      </div>
      {error ? <Alert className="top-alert" type="warning" showIcon closable message="模型网关提示" description={error} onClose={() => setError(null)} /> : null}
      {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}

      <Card title="模型路由" size="small" className="model-panel">
        <Table<Route>
          rowKey="route_id"
          size="small"
          loading={loading}
          pagination={false}
          scroll={{ x: 920 }}
          dataSource={routes}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无模型路由" /> }}
          columns={[
            { title: '稳定别名', dataIndex: 'name', width: 170 },
            { title: '场景', dataIndex: 'workload', width: 118, render: () => '事件分析' },
            { title: '模型目标', width: 310, render: (_, route) => route.targets.length ? route.targets.map((target) => <Tag color={target.available ? 'blue' : 'default'} key={target.model_id}>{target.priority}. {target.model_name} / {target.provider_name}</Tag>) : <Tag color="warning">未配置</Tag> },
            { title: '状态', width: 100, render: (_, route) => <Tag color={route.enabled ? 'green' : 'default'}>{route.enabled ? '启用' : '停用'}</Tag> },
            {
              title: '操作', fixed: 'right', width: 134,
              render: (_, route) => <Space size={2}>
                <Tooltip title="配置主模型和备用模型"><Button aria-label="配置主模型和备用模型" type="text" size="small" icon={<ListOrdered size={16} />} onClick={() => openTargets(route)} /></Tooltip>
                <Tooltip title="编辑模型路由"><Button aria-label="编辑模型路由" type="text" size="small" icon={<Pencil size={16} />} onClick={() => openRoute(route)} /></Tooltip>
                <Popconfirm title="删除模型路由？" description="已被许可证授权的路由不能删除。" okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void deleteRoute(route)}><Tooltip title="删除模型路由"><Button aria-label="删除模型路由" type="text" danger size="small" icon={<Trash2 size={16} />} /></Tooltip></Popconfirm>
              </Space>,
            },
          ]}
        />
      </Card>

      <Card title="调用记录" size="small" className="model-panel">
        <Table<Usage>
          rowKey="request_id"
          size="small"
          loading={loading}
          pagination={{ pageSize: 10, showSizeChanger: false }}
          scroll={{ x: 980 }}
          dataSource={usage}
          columns={[
            { title: '时间', dataIndex: 'created_at', width: 178, render: (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false }) },
            { title: '许可证', dataIndex: 'license_id', width: 130, ellipsis: true },
            { title: '安装实例', dataIndex: 'installation_id', width: 138, ellipsis: true },
            { title: '结果', dataIndex: 'result', width: 92, render: (value: string) => <Tag color={value === 'success' ? 'green' : 'red'}>{value === 'success' ? '成功' : '失败'}</Tag> },
            { title: '尝试', dataIndex: 'attempt_count', width: 70 },
            { title: '延迟', dataIndex: 'latency_ms', width: 88, render: (value: number | null) => value === null ? '-' : String(value) + 'ms' },
            { title: 'Token', dataIndex: 'total_tokens', width: 76, render: (value: number | null) => value ?? '-' },
            { title: '状态分类', dataIndex: 'status_category', width: 170 },
          ]}
        />
      </Card>

      <Drawer title={routeDrawer === 'create' ? '新增模型路由' : '编辑模型路由：' + (routeDrawer?.name ?? '')} width={440} open={Boolean(routeDrawer)} onClose={() => setRouteDrawer(null)} extra={<Button type="primary" loading={working} onClick={() => routeForm.submit()}>保存</Button>}>
        <Form form={routeForm} layout="vertical" preserve={false} onFinish={(values) => void saveRoute(values)}>
          <Form.Item name="name" label="稳定别名" rules={[{ required: true, message: '请输入客户可见的模型别名' }]} extra="例如：标准事件分析。切换真实模型时不需要修改本地中心。"><Input /></Form.Item>
          <Form.Item name="enabled" label="启用状态" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
        </Form>
      </Drawer>

      <Drawer title={'配置模型目标：' + (targetRoute?.name ?? '')} width={560} open={Boolean(targetRoute)} onClose={() => setTargetRoute(null)} extra={<Button type="primary" loading={working} onClick={() => void saveTargets()}>保存目标</Button>}>
        <Alert type="info" showIcon message="主模型失败时，仅网络、限流和服务端错误会按优先级尝试备用模型。" />
        {targetValues.map((target, index) => (
          <Space key={target.model_id + '-' + index} className="gateway-target-row" wrap>
            <InputNumber min={1} max={100} value={target.priority} onChange={(value) => setTargetValues((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, priority: Number(value ?? index + 1) } : item))} />
            <Select className="gateway-target-select" value={target.model_id || undefined} placeholder="选择已健康的模型" options={usableModels.map((model) => ({ value: model.model_id, label: model.display_name }))} onChange={(value) => setTargetValues((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, model_id: value } : item))} />
            <Tooltip title="移除此目标"><Button type="text" danger icon={<Trash2 size={16} />} disabled={targetValues.length === 1} onClick={() => setTargetValues((items) => items.filter((_, itemIndex) => itemIndex !== index))} /></Tooltip>
          </Space>
        ))}
        <Button icon={<Plus size={16} />} onClick={() => setTargetValues((items) => [...items, { model_id: '', priority: items.length + 1 }])}>添加备用模型</Button>
      </Drawer>
    </section>
  );
}

async function apiJson<T = unknown>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = '请求失败：' + response.status;
    try {
      const body = await response.json() as { detail?: unknown };
      detail = String(body.detail || detail);
    } catch {
      // Keep the safe status message when the response has no JSON body.
    }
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
