import { useEffect, useMemo, useState } from 'react';
import {
  Button,
  Alert,
  AutoComplete,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Tree,
  Typography,
} from 'antd';
import type { DataNode } from 'antd/es/tree';
import { ClipboardCopy, FolderTree, ListPlus, ListTree, Pencil, Plus, Settings2, Trash2 } from 'lucide-react';
import { AssetCredentialBindings } from './AssetCredentialBindings';
import { AssetBatchEntry } from './AssetBatchEntry';
import { AssetRelatedRecords } from './AssetRelatedRecords';
import type { RelatedActionRun, RelatedApproval, RelatedCollectionJob, RelatedCollectionRun, RelatedIncident } from './AssetRelatedRecords';

export type AssetRow = {
  asset_id: string;
  hostname: string;
  ip: string;
  ssh_port: number;
  asset_type: string;
  os_type: string;
  credential_id?: string | null;
  tags: string[];
  health_status: string;
  platform_id?: string | null;
  platform_name?: string | null;
  node_id?: string | null;
  node_path?: string | null;
  created_at?: string | null;
};

export type CredentialRow = {
  credential_id: string;
  name: string;
  username: string;
  auth_type: string;
  is_active: boolean;
  is_configured: boolean;
  secret_mask: string;
  created_at?: string | null;
  updated_at?: string | null;
  binding_count: number;
};

type AssetPlatform = {
  platform_id: string;
  name: string;
  category: string;
  protocols: string[];
  default_port: number | null;
  field_schema: unknown;
  capability_level: string;
  builtin: boolean;
  enabled: boolean;
  asset_count: number;
};

type AssetNode = {
  node_id: string;
  name: string;
  parent_id?: string | null;
  path: string;
  asset_count: number;
};

type AssetFormValues = {
  hostname: string;
  ip: string;
  ssh_port: number;
  platform_id: string;
  node_id?: string;
  tags?: string;
  login_account?: string;
  credential_id?: string;
  password?: string;
};
type PlatformFormValues = { platform_id: string; name: string; category: string; protocols: string[]; default_port?: number; field_schema?: string; enabled?: boolean };
type NodeFormValues = { name: string; parent_id?: string };
type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

type Props = {
  assets: AssetRow[];
  credentials: CredentialRow[];
  collectionJobs: RelatedCollectionJob[];
  collectionRuns: RelatedCollectionRun[];
  incidents: RelatedIncident[];
  approvals: RelatedApproval[];
  actionRuns: RelatedActionRun[];
  role: 'system_admin' | 'operations_user';
  loading: boolean;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
  copyText: (text: string, labelText?: string) => Promise<void>;
};

const categoryText: Record<string, string> = {
  host: '主机',
  network: '网络设备',
  database: '数据库',
  middleware: '中间件',
  container: '容器',
  cloud: '云资源',
  web: 'Web 服务',
};

const capabilityText: Record<string, string> = {
  managed: '仅纳管',
  monitoring: '监控采集',
  inspection: '巡检采集',
  execution: '可执行',
};

const healthText: Record<string, string> = {
  healthy: '健康',
  warning: '需关注',
  unreachable: '登录探测失败',
  unknown: '未知',
  failed: '异常',
};

function label(map: Record<string, string>, value?: string | null) {
  if (!value) return '-';
  return map[value] ?? value;
}

function healthColor(value: string) {
  if (value === 'healthy') return 'green';
  if (value === 'warning') return 'gold';
  if (value === 'failed') return 'red';
  return 'default';
}

function jsonRequest(method: 'POST' | 'PATCH' | 'DELETE', body?: unknown): RequestInit {
  return body === undefined
    ? { method }
    : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function splitTags(value?: string) {
  return value ? value.split(/[,，]/).map((item) => item.trim()).filter(Boolean) : [];
}

function parseFieldSchema(value?: string): Record<string, unknown> {
  if (!value?.trim()) return {};
  const parsed: unknown = JSON.parse(value);
  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('field_schema must be an object');
  return parsed as Record<string, unknown>;
}

function buildNodeTree(nodes: AssetNode[]): DataNode[] {
  const byParent = new Map<string, AssetNode[]>();
  const knownIds = new Set(nodes.map((node) => node.node_id));
  nodes.forEach((node) => {
    const parent = node.parent_id && knownIds.has(node.parent_id) ? node.parent_id : '__root__';
    byParent.set(parent, [...(byParent.get(parent) ?? []), node]);
  });
  const makeChildren = (parent: string): DataNode[] => (byParent.get(parent) ?? []).map((node) => ({
    key: node.node_id,
    title: <span>{node.name} <Typography.Text type="secondary">{node.asset_count}</Typography.Text></span>,
    children: makeChildren(node.node_id),
  }));
  return makeChildren('__root__');
}

function platformTree(platforms: AssetPlatform[]): DataNode[] {
  const groups = new Map<string, AssetPlatform[]>();
  platforms.forEach((platform) => groups.set(platform.category, [...(groups.get(platform.category) ?? []), platform]));
  return [...groups.entries()].map(([category, items]) => ({
    key: `category:${category}`,
    title: label(categoryText, category),
    selectable: false,
    children: items.map((platform) => ({
      key: `platform:${platform.platform_id}`,
      title: <span>{platform.name} <Typography.Text type="secondary">{platform.asset_count}</Typography.Text></span>,
    })),
  }));
}

export function AssetManagement({ assets, credentials, collectionJobs, collectionRuns, incidents, approvals, actionRuns, role, loading, working, request, runAction, copyText }: Props) {
  const [platforms, setPlatforms] = useState<AssetPlatform[]>([]);
  const [nodes, setNodes] = useState<AssetNode[]>([]);
  const [structureLoading, setStructureLoading] = useState(true);
  const [structureError, setStructureError] = useState<string | null>(null);
  const [filterMode, setFilterMode] = useState<'组织树' | '类型树'>('组织树');
  const [search, setSearch] = useState('');
  const [selectedPlatformId, setSelectedPlatformId] = useState<string | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [assetEditor, setAssetEditor] = useState<AssetRow | 'new' | null>(null);
  const [assetDetail, setAssetDetail] = useState<AssetRow | null>(null);
  const [platformDrawer, setPlatformDrawer] = useState(false);
  const [nodeDrawer, setNodeDrawer] = useState(false);
  const [platformEditor, setPlatformEditor] = useState<AssetPlatform | 'new' | null>(null);
  const [nodeEditor, setNodeEditor] = useState<AssetNode | 'new' | null>(null);
  const [assetBatchOpen, setAssetBatchOpen] = useState(false);
  const [assetForm] = Form.useForm<AssetFormValues>();
  const [platformForm] = Form.useForm<PlatformFormValues>();
  const [nodeForm] = Form.useForm<NodeFormValues>();
  const readonly = role !== 'system_admin' && role !== 'operations_user';
  const selectedCredentialId = Form.useWatch('credential_id', assetForm);
  const credentialOptions = useMemo(() => credentials
    .filter((credential) => credential.is_active && credential.auth_type === 'password')
    .map((credential) => ({
      key: credential.credential_id,
      value: credential.username,
      label: `${credential.name}（${credential.username}）`,
      credentialId: credential.credential_id,
    })), [credentials]);

  const loadStructure = async () => {
    setStructureLoading(true);
    try {
      const [platformResponse, nodeResponse] = await Promise.all([
        request<{ items: AssetPlatform[] }>('/api/asset-platforms'),
        request<{ items: AssetNode[] }>('/api/asset-nodes'),
      ]);
      setPlatforms(platformResponse.items);
      setNodes(nodeResponse.items);
      setStructureError(null);
    } catch {
      setStructureError('平台或组织树加载失败，请刷新后重试。');
    } finally {
      setStructureLoading(false);
    }
  };

  useEffect(() => {
    void loadStructure();
  }, []);

  useEffect(() => {
    setAssetDetail((current) => current ? assets.find((asset) => asset.asset_id === current.asset_id) ?? current : null);
  }, [assets]);

  const filteredAssets = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return assets.filter((asset) => {
      if (selectedPlatformId && asset.platform_id !== selectedPlatformId) return false;
      if (selectedNodeId && asset.node_id !== selectedNodeId) return false;
      if (!query) return true;
      return [asset.hostname, asset.ip, asset.platform_name, asset.node_path, asset.asset_id]
        .filter(Boolean)
        .some((value) => String(value).toLocaleLowerCase().includes(query));
    });
  }, [assets, search, selectedNodeId, selectedPlatformId]);

  async function mutate(message: string, action: () => Promise<unknown>, reloadStructure = true) {
    const result = await runAction(message, action);
    if (result !== null && reloadStructure) void loadStructure();
    return result;
  }

  function openAssetEditor(asset: AssetRow | 'new') {
    setAssetEditor(asset);
    if (asset === 'new') {
      assetForm.resetFields();
      assetForm.setFieldsValue({ ssh_port: 22, platform_id: 'host_linux' });
      return;
    }
    assetForm.setFieldsValue({
      hostname: asset.hostname,
      ip: asset.ip,
      ssh_port: asset.ssh_port,
      platform_id: asset.platform_id ?? asset.asset_type,
      node_id: asset.node_id ?? undefined,
      tags: asset.tags.join('，'),
    });
  }

  function openPlatformEditor(platform: AssetPlatform | 'new') {
    setPlatformEditor(platform);
    if (platform === 'new') {
      platformForm.resetFields();
      platformForm.setFieldsValue({ category: 'host', protocols: ['ssh'], default_port: 22, enabled: true, field_schema: '{}' });
      return;
    }
    platformForm.setFieldsValue({
      name: platform.name,
      category: platform.category,
      protocols: platform.protocols,
      default_port: platform.default_port ?? undefined,
      enabled: platform.enabled,
      field_schema: JSON.stringify(platform.field_schema ?? {}, null, 2),
    });
  }

  function onPlatformChange(platformId: string) {
    const platform = platforms.find((item) => item.platform_id === platformId);
    if (platform?.default_port) assetForm.setFieldValue('ssh_port', platform.default_port);
  }

  function openNodeEditor(node: AssetNode | 'new') {
    setNodeEditor(node);
    nodeForm.resetFields();
    nodeForm.setFieldsValue(node === 'new' ? {} : { name: node.name, parent_id: node.parent_id ?? undefined });
  }

  return (
    <section className="asset-management" aria-label="资产管理">
      <div className="asset-toolbar">
        <Space wrap>
          {!readonly ? <Button type="primary" icon={<Plus size={16} />} onClick={() => openAssetEditor('new')}>新增资产</Button> : null}
          {!readonly ? <Button icon={<ListPlus size={16} />} onClick={() => setAssetBatchOpen(true)}>批量录入</Button> : null}
          {!readonly ? <Button icon={<Settings2 size={16} />} onClick={() => setPlatformDrawer(true)}>平台管理</Button> : null}
          {!readonly ? <Button icon={<FolderTree size={16} />} onClick={() => setNodeDrawer(true)}>节点管理</Button> : null}
        </Space>
        <Input.Search allowClear value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索名称、地址、平台或节点" className="asset-search" />
      </div>

      <div className="asset-workspace">
        <aside className="asset-filter-pane">
          <Segmented
            block
            value={filterMode}
            onChange={(value) => {
              setFilterMode(value as '组织树' | '类型树');
              setSelectedNodeId(null);
              setSelectedPlatformId(null);
            }}
            options={['组织树', '类型树']}
          />
          <div className="asset-filter-heading"><ListTree size={15} />{filterMode}</div>
          {structureError ? <Alert type="warning" showIcon message={structureError} /> : null}
          {structureLoading ? <Typography.Text type="secondary">正在加载树结构...</Typography.Text> : <Tree
            blockNode
            showLine
            className="asset-filter-tree"
            treeData={filterMode === '组织树' ? buildNodeTree(nodes) : platformTree(platforms)}
            selectedKeys={filterMode === '组织树' ? selectedNodeId ? [selectedNodeId] : [] : selectedPlatformId ? [`platform:${selectedPlatformId}`] : []}
            onSelect={(keys) => {
              const key = String(keys[0] ?? '');
              if (filterMode === '组织树') setSelectedNodeId(key || null);
              if (filterMode === '类型树' && key.startsWith('platform:')) setSelectedPlatformId(key.slice('platform:'.length));
            }}
          />}
          {(selectedNodeId || selectedPlatformId) ? <Button type="link" size="small" onClick={() => { setSelectedNodeId(null); setSelectedPlatformId(null); }}>清除筛选</Button> : null}
        </aside>

        <div className="asset-table-pane">
          <Table
            rowKey="asset_id"
            size="small"
            loading={loading}
            scroll={{ x: 980 }}
            pagination={{ size: 'small', pageSize: 20, showSizeChanger: false, showTotal: (total) => `共 ${total} 台资产` }}
            dataSource={filteredAssets}
            columns={[
              { title: '名称', dataIndex: 'hostname', width: 150, render: (value: string, row: AssetRow) => <Button type="link" className="asset-name-link" onClick={() => setAssetDetail(row)}>{value}</Button> },
              { title: '地址', dataIndex: 'ip', width: 148 },
              { title: '端口', dataIndex: 'ssh_port', width: 74 },
              { title: '平台', dataIndex: 'platform_name', width: 128, render: (value: string | null, row: AssetRow) => value || label(categoryText, row.asset_type) },
              { title: '节点', dataIndex: 'node_path', width: 170, render: (value: string | null) => value || '-' },
              { title: '状态', dataIndex: 'health_status', width: 94, render: (value: string) => <Tag color={healthColor(value)}>{label(healthText, value)}</Tag> },
              { title: '技术 ID', dataIndex: 'asset_id', width: 150, render: (value: string) => <Typography.Text code>{value}</Typography.Text> },
              {
                title: '操作', fixed: 'right', width: readonly ? 92 : 176,
                render: (_, row: AssetRow) => (
                  <Space size={4}>
                    <Tooltip title="复制资产 ID"><Button type="text" size="small" icon={<ClipboardCopy size={15} />} onClick={() => void copyText(row.asset_id, '资产 ID')} /></Tooltip>
                    {!readonly ? <Tooltip title="编辑资产"><Button type="text" size="small" icon={<Pencil size={15} />} onClick={() => openAssetEditor(row)} /></Tooltip> : null}
                    {!readonly ? <Popconfirm title="删除此资产？" description="该操作不可撤销。" okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void mutate('资产已删除', () => request(`/api/assets/${row.asset_id}`, jsonRequest('DELETE')))}><Tooltip title="删除资产"><Button type="text" danger size="small" icon={<Trash2 size={15} />} /></Tooltip></Popconfirm> : null}
                  </Space>
                ),
              },
            ]}
          />
        </div>
      </div>

      <Drawer title="批量录入资产" width={1040} rootClassName="asset-batch-drawer" open={assetBatchOpen} onClose={() => setAssetBatchOpen(false)} destroyOnClose>
        <AssetBatchEntry working={working} request={request} runAction={runAction} onCreated={loadStructure} onClose={() => setAssetBatchOpen(false)} />
      </Drawer>

      <Modal
        title={assetEditor === 'new' ? '新增资产' : `编辑资产：${assetEditor?.hostname ?? ''}`}
        width={720}
        rootClassName="asset-editor-modal"
        open={Boolean(assetEditor)}
        confirmLoading={working}
        okText="保存"
        cancelText="取消"
        onCancel={() => setAssetEditor(null)}
        onOk={() => assetForm.submit()}
      >
        <Form form={assetForm} layout="vertical" onFinish={async (values) => {
          const platformId = values.platform_id;
          const body = {
            hostname: values.hostname,
            ip: values.ip,
            ssh_port: values.ssh_port,
            platform_id: platformId,
            node_id: values.node_id,
            asset_type: platformId,
            tags: splitTags(values.tags),
          };
          let result: unknown;
          if (assetEditor === 'new') {
            const credentialId = values.credential_id?.trim();
            const item = {
              hostname: values.hostname,
              ip: values.ip,
              login_port: values.ssh_port,
              platform_id: platformId,
              node_id: values.node_id,
              tags: splitTags(values.tags),
              ...(credentialId
                ? { credential_id: credentialId }
                : { username: values.login_account?.trim(), password: values.password }),
            };
            result = await mutate(
              '资产已保存，正在自动探测登录方式和系统类型',
              () => request('/api/assets/batch', jsonRequest('POST', { items: [item] })),
            );
          } else {
            result = await mutate('资产已更新', () => request(`/api/assets/${assetEditor?.asset_id}`, jsonRequest('PATCH', body)));
          }
          if (result !== null) setAssetEditor(null);
        }}>
          <Form.Item name="hostname" label="名称" rules={[{ required: true, message: '请输入资产名称' }]}><Input /></Form.Item>
          <div className="asset-form-row asset-form-address-row">
            <Form.Item name="ip" label="地址" rules={[{ required: true, message: '请输入地址' }]}><Input placeholder="10.0.0.10" /></Form.Item>
            <Form.Item name="ssh_port" label="端口" rules={[{ required: true, message: '请输入端口' }]}><InputNumber min={1} max={65535} className="asset-number-input" /></Form.Item>
          </div>
          {assetEditor === 'new' ? <div className="asset-form-row asset-form-credential-row">
            <Form.Item
              name="login_account"
              label="账号 / 已有凭据"
              rules={[{ required: true, whitespace: true, message: '请输入账号或选择已有凭据' }]}
              extra="手动输入账号时需填写密码；选择已有凭据时直接使用已保存的密文。"
            >
              <AutoComplete
                options={credentialOptions}
                placeholder="输入登录账号，或选择已有凭据"
                filterOption={(inputValue, option) => String(option?.label ?? '').toLocaleLowerCase().includes(inputValue.toLocaleLowerCase())}
                onSelect={(_value, option) => {
                  assetForm.setFieldValue('credential_id', option.credentialId);
                  assetForm.setFieldValue('password', undefined);
                }}
                onChange={(value) => {
                  const currentId = assetForm.getFieldValue('credential_id');
                  const current = credentials.find((credential) => credential.credential_id === currentId);
                  if (!current || current.username !== value) assetForm.setFieldValue('credential_id', undefined);
                }}
              />
            </Form.Item>
            <Form.Item name="credential_id" hidden><Input /></Form.Item>
            <Form.Item
              name="password"
              label="密码"
              dependencies={['credential_id']}
              rules={[({ getFieldValue }) => ({
                validator: async (_, value) => {
                  if (getFieldValue('credential_id') || (typeof value === 'string' && value.length > 0)) return;
                  throw new Error('请输入登录密码');
                },
              })]}
            >
              <Input.Password
                autoComplete="new-password"
                disabled={Boolean(selectedCredentialId)}
                placeholder={selectedCredentialId ? '使用已保存的密文凭据' : '请输入登录密码'}
              />
            </Form.Item>
          </div> : null}
          <div className="asset-form-row asset-form-catalog-row">
            <Form.Item name="platform_id" label="资产平台" rules={[{ required: true, message: '请选择资产平台' }]}><Select options={platforms.map((platform) => ({ value: platform.platform_id, label: platform.name, disabled: !platform.enabled }))} onChange={onPlatformChange} /></Form.Item>
            <Form.Item name="node_id" label="归属节点"><Select allowClear options={nodes.map((node) => ({ value: node.node_id, label: node.path || node.name }))} /></Form.Item>
          </div>
          {assetEditor === 'new' ? <Alert className="asset-discovery-note" type="info" showIcon message="系统类型由登录探测自动识别并回填" /> : null}
          <Form.Item name="tags" label="标签"><Input placeholder="生产，Web 服务" /></Form.Item>
        </Form>
      </Modal>

      <Drawer title={assetDetail ? `资产详情：${assetDetail.hostname}` : '资产详情'} width={680} open={Boolean(assetDetail)} onClose={() => setAssetDetail(null)}>
        {assetDetail ? <Tabs items={[
          { key: 'basic', label: '基本信息', children: <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="名称">{assetDetail.hostname}</Descriptions.Item>
            <Descriptions.Item label="地址">{assetDetail.ip}</Descriptions.Item>
            <Descriptions.Item label="端口">{assetDetail.ssh_port}</Descriptions.Item>
            <Descriptions.Item label="平台">{assetDetail.platform_name || assetDetail.platform_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="节点">{assetDetail.node_path || assetDetail.node_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="兼容类型">{assetDetail.asset_type}</Descriptions.Item>
            <Descriptions.Item label="系统类型">{assetDetail.os_type}</Descriptions.Item>
            <Descriptions.Item label="状态"><Tag color={healthColor(assetDetail.health_status)}>{label(healthText, assetDetail.health_status)}</Tag></Descriptions.Item>
            <Descriptions.Item label="技术 ID"><Typography.Text code>{assetDetail.asset_id}</Typography.Text></Descriptions.Item>
          </Descriptions> },
          { key: 'credential', label: '账号凭据', children: <AssetCredentialBindings asset={assetDetail} credentials={credentials} role={role} working={working} request={request} runAction={runAction} /> },
          { key: 'inspection', label: '巡检记录', children: <AssetRelatedRecords kind="inspection" assetId={assetDetail.asset_id} collectionJobs={collectionJobs} collectionRuns={collectionRuns} incidents={incidents} approvals={approvals} actionRuns={actionRuns} request={request} /> },
          { key: 'incident', label: '关联事件', children: <AssetRelatedRecords kind="incident" assetId={assetDetail.asset_id} collectionJobs={collectionJobs} collectionRuns={collectionRuns} incidents={incidents} approvals={approvals} actionRuns={actionRuns} request={request} /> },
          { key: 'approval', label: '审批执行', children: <AssetRelatedRecords kind="approval" assetId={assetDetail.asset_id} collectionJobs={collectionJobs} collectionRuns={collectionRuns} incidents={incidents} approvals={approvals} actionRuns={actionRuns} request={request} /> },
          { key: 'activity', label: '活动记录', children: <AssetRelatedRecords kind="activity" assetId={assetDetail.asset_id} collectionJobs={collectionJobs} collectionRuns={collectionRuns} incidents={incidents} approvals={approvals} actionRuns={actionRuns} request={request} /> },
        ]} /> : null}
      </Drawer>

      <Drawer title="平台管理" width={720} open={platformDrawer} onClose={() => { setPlatformDrawer(false); setPlatformEditor(null); }} extra={!readonly ? <Button type="primary" icon={<Plus size={16} />} onClick={() => openPlatformEditor('new')}>新增平台</Button> : null}>
        <Table rowKey="platform_id" size="small" loading={structureLoading} pagination={false} scroll={{ x: 660 }} dataSource={platforms} columns={[
          { title: '名称', dataIndex: 'name', width: 150 },
          { title: '分类', dataIndex: 'category', width: 105, render: (value: string) => label(categoryText, value) },
          { title: '协议', dataIndex: 'protocols', width: 120, render: (value: string[]) => value.join(' / ') || '-' },
          { title: '能力', dataIndex: 'capability_level', width: 105, render: (value: string, row: AssetPlatform) => <Tag color={row.builtin ? 'blue' : 'default'}>{row.builtin ? label(capabilityText, value) : '仅纳管'}</Tag> },
          { title: '资产', dataIndex: 'asset_count', width: 68 },
          { title: '操作', width: 108, render: (_, row: AssetPlatform) => readonly ? '-' : row.builtin ? <Tooltip title="内置平台受保护，不能编辑或删除"><Space size={2}><Button type="text" size="small" disabled icon={<Pencil size={15} />} /><Button type="text" size="small" danger disabled icon={<Trash2 size={15} />} /></Space></Tooltip> : <Space size={4}><Button type="text" size="small" icon={<Pencil size={15} />} onClick={() => openPlatformEditor(row)} /><Popconfirm title="删除此自定义平台？" okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void mutate('自定义平台已删除', () => request(`/api/asset-platforms/${row.platform_id}`, jsonRequest('DELETE')))}><Button type="text" danger size="small" icon={<Trash2 size={15} />} /></Popconfirm></Space> },
        ]} />
        <Modal title={platformEditor === 'new' ? '新增自定义平台' : `编辑平台：${platformEditor?.name ?? ''}`} open={Boolean(platformEditor)} confirmLoading={working} okText="保存" cancelText="取消" onCancel={() => setPlatformEditor(null)} onOk={() => platformForm.submit()}>
          <Form form={platformForm} layout="vertical" onFinish={async (values) => {
            let fieldSchema: unknown;
            try { fieldSchema = parseFieldSchema(values.field_schema); } catch { platformForm.setFields([{ name: 'field_schema', errors: ['字段定义必须是 JSON 对象'] }]); return; }
            const body = {
              name: values.name,
              category: values.category,
              protocols: values.protocols,
              default_port: values.default_port,
              field_schema: fieldSchema,
              capability_level: 'inventory',
              enabled: values.enabled ?? true,
              ...(platformEditor === 'new' ? { platform_id: values.platform_id } : {}),
            };
            const result = platformEditor === 'new'
              ? await mutate('自定义平台已创建', () => request('/api/asset-platforms', jsonRequest('POST', body)))
              : await mutate('自定义平台已更新', () => request(`/api/asset-platforms/${platformEditor?.platform_id}`, jsonRequest('PATCH', body)));
            if (result !== null) setPlatformEditor(null);
          }}>
            {platformEditor === 'new' ? <Form.Item name="platform_id" label="平台 ID" rules={[{ required: true, message: '请输入平台 ID' }, { pattern: /^[a-z][a-z0-9_]{0,63}$/, message: '仅限小写字母、数字和下划线' }]}><Input /></Form.Item> : null}
            <Form.Item name="name" label="平台名称" rules={[{ required: true, message: '请输入平台名称' }]}><Input /></Form.Item>
            <Form.Item name="category" label="分类" rules={[{ required: true, message: '请选择分类' }]}><Select options={Object.entries(categoryText).map(([value, text]) => ({ value, label: text }))} /></Form.Item>
            <Form.Item name="protocols" label="协议" rules={[{ required: true, message: '请选择协议' }]}><Select mode="tags" options={['ssh', 'https', 'http', 'snmp', 'jdbc'].map((value) => ({ value }))} /></Form.Item>
            <Form.Item name="default_port" label="默认端口"><InputNumber min={1} max={65535} className="asset-number-input" /></Form.Item>
            <Form.Item label="能力"><Tag color="default">仅纳管</Tag></Form.Item>
            <Form.Item name="field_schema" label="字段定义 (JSON)"><Input.TextArea rows={4} /></Form.Item>
          </Form>
        </Modal>
      </Drawer>

      <Drawer title="节点管理" width={680} open={nodeDrawer} onClose={() => { setNodeDrawer(false); setNodeEditor(null); }} extra={!readonly ? <Button type="primary" icon={<Plus size={16} />} onClick={() => openNodeEditor('new')}>新增节点</Button> : null}>
        <Table rowKey="node_id" size="small" loading={structureLoading} pagination={false} scroll={{ x: 600 }} dataSource={nodes} columns={[
          { title: '名称', dataIndex: 'name', width: 140 },
          { title: '路径', dataIndex: 'path', width: 210 },
          { title: '资产', dataIndex: 'asset_count', width: 72 },
          { title: '技术 ID', dataIndex: 'node_id', width: 150, render: (value: string) => <Typography.Text code>{value}</Typography.Text> },
          { title: '操作', width: 96, render: (_, row: AssetNode) => readonly ? '-' : <Space size={4}><Button type="text" size="small" icon={<Pencil size={15} />} onClick={() => openNodeEditor(row)} /><Popconfirm title="删除此节点？" description="节点下仍有资产时，服务端会拒绝删除。" okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void mutate('节点已删除', () => request(`/api/asset-nodes/${row.node_id}`, jsonRequest('DELETE')))}><Button type="text" danger size="small" icon={<Trash2 size={15} />} /></Popconfirm></Space> },
        ]} />
        <Modal title={nodeEditor === 'new' ? '新增节点' : `编辑节点：${nodeEditor?.name ?? ''}`} open={Boolean(nodeEditor)} confirmLoading={working} okText="保存" cancelText="取消" onCancel={() => setNodeEditor(null)} onOk={() => nodeForm.submit()}>
          <Form form={nodeForm} layout="vertical" onFinish={async (values) => {
            const result = nodeEditor === 'new'
              ? await mutate('节点已创建', () => request('/api/asset-nodes', jsonRequest('POST', values)))
              : await mutate('节点已更新', () => request(`/api/asset-nodes/${nodeEditor?.node_id}`, jsonRequest('PATCH', values)));
            if (result !== null) setNodeEditor(null);
          }}>
            <Form.Item name="name" label="节点名称" rules={[{ required: true, message: '请输入节点名称' }]}><Input /></Form.Item>
            <Form.Item name="parent_id" label="上级节点"><Select allowClear options={nodes.filter((node) => node.node_id !== (nodeEditor === 'new' ? undefined : nodeEditor?.node_id)).map((node) => ({ value: node.node_id, label: node.path || node.name }))} /></Form.Item>
          </Form>
        </Modal>
      </Drawer>
    </section>
  );
}
