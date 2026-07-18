import React, { useEffect, useMemo, useState } from 'react';
import ReactDOM from 'react-dom/client';
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  ConfigProvider,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Layout,
  Menu,
  Modal,
  Progress,
  Space,
  Statistic,
  Table,
  Tag,
  theme as antdTheme,
  Tooltip,
  Typography,
} from 'antd';
import zhCN from 'antd/locale/zh_CN';
import type { FormInstance } from 'antd';
import { BarChart3, Bot, Boxes, Building2, ClipboardCopy, FileKey2, LogOut, PackageCheck, Plus, RadioTower, RefreshCcw, ScrollText, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { LicenseModelAccess, ModelManagement } from './ModelManagement';
import { ModelGateway } from './ModelGateway';
import './styles.css';

type CountMap = Record<string, number>;
type CloudSection = 'overview' | 'customers' | 'licenses' | 'installations' | 'models' | 'gateway' | 'packages' | 'audit';
type AuthUser = { username: string; role: 'cloud_admin'; role_label: string };
type LoginValues = { username: string; password: string };

type CloudOverview = {
  license_count: number;
  installation_count: number;
  active_installation_count: number;
  heartbeat_count: number;
  license_summary: { total: number; by_status: CountMap; total_asset_limit: number };
  installation_summary: { total: number; active: number; by_version: CountMap; by_license_status: CountMap };
  heartbeat_summary: { total: number; active: number; late: number; by_status: CountMap };
  asset_usage_summary: { used_assets: number; max_assets: number; usage_percent: number };
  recent_audit_items: Array<{ audit_id: number; event_type: string; payload: Record<string, unknown>; created_at: string | null }>;
};

type LicenseRow = {
  license_id: string;
  customer_id: string;
  partner_id: string;
  max_assets: number;
  status: string;
  expires_at: string | null;
};

type InstallationRow = {
  installation_id: string;
  customer_id: string;
  partner_id: string;
  center_version: string;
  asset_count: number;
  heartbeat_status: string;
  last_heartbeat_at: string | null;
};

type CustomerRow = {
  customer_id: string;
  partner_id: string;
  license_count: number;
  max_assets: number;
  status: string;
};

type CloudPayload = {
  dashboard: CloudOverview;
  licenses: LicenseRow[];
  installations: InstallationRow[];
};

const emptyCloudOverview: CloudOverview = {
  license_count: 0,
  installation_count: 0,
  active_installation_count: 0,
  heartbeat_count: 0,
  license_summary: { total: 0, by_status: {}, total_asset_limit: 0 },
  installation_summary: { total: 0, active: 0, by_version: {}, by_license_status: {} },
  heartbeat_summary: { total: 0, active: 0, late: 0, by_status: {} },
  asset_usage_summary: { used_assets: 0, max_assets: 0, usage_percent: 0 },
  recent_audit_items: [],
};

const statusText: Record<string, string> = {
  active: '有效',
  trial: '试用',
  activated: '已激活',
  late: '延迟',
  expired: '已过期',
  disabled: '已停用',
  unknown: '未知',
};

const eventText: Record<string, string> = {
  license_created: '创建许可证',
  installation_activated: '激活安装实例',
  installation_heartbeat: '安装实例心跳',
};

const featureText: Record<string, string> = {
  collection: '采集',
  ai_analysis: 'AI 分析',
  playbook_execution: 'Playbook 执行',
  weekly_report: '周报',
};

const cloudSectionText: Record<CloudSection, string> = {
  overview: '总览',
  customers: '客户伙伴',
  licenses: '许可证',
  installations: '安装实例',
  models: '模型管理',
  gateway: '模型网关',
  packages: '发布包',
  audit: '云端审计',
};

function App() {
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [authWorking, setAuthWorking] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [payload, setPayload] = useState<CloudPayload>({ dashboard: emptyCloudOverview, licenses: [], installations: [] });
  const [activeSection, setActiveSection] = useState<CloudSection>('overview');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const [licenseModalOpen, setLicenseModalOpen] = useState(false);
  const [detail, setDetail] = useState<{ title: string; content: React.ReactNode } | null>(null);
  const [licenseForm] = Form.useForm();
  const [loginForm] = Form.useForm<LoginValues>();

  async function refreshData() {
    setLoading(true);
    try {
      const [dashboard, licenses, installations] = await Promise.all([
        apiJson<CloudOverview>('/api/cloud/dashboard'),
        fetchItems<LicenseRow>('/api/cloud/licenses'),
        fetchItems<InstallationRow>('/api/cloud/installations'),
      ]);
      setPayload({ dashboard, licenses, installations });
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    apiJson<AuthUser>('/api/auth/me')
      .then((user) => {
        setCurrentUser(user);
        return refreshData();
      })
      .catch(() => setCurrentUser(null))
      .finally(() => setAuthChecking(false));
    const resetAuth = () => setCurrentUser(null);
    window.addEventListener('smartops-auth-expired', resetAuth);
    return () => window.removeEventListener('smartops-auth-expired', resetAuth);
  }, []);

  async function submitLogin(values: LoginValues) {
    setAuthWorking(true);
    setAuthError(null);
    try {
      const user = await apiJson<AuthUser>('/api/auth/login', postBody(values));
      setCurrentUser(user);
      loginForm.resetFields(['password']);
      await refreshData();
    } catch (err) {
      setAuthError(errorMessage(err));
    } finally {
      setAuthWorking(false);
    }
  }

  async function signOut() {
    await apiJson('/api/auth/logout', { method: 'POST' });
    setCurrentUser(null);
    setPayload({ dashboard: emptyCloudOverview, licenses: [], installations: [] });
  }

  const versionCount = useMemo(() => Object.keys(payload.dashboard.installation_summary.by_version ?? {}).length, [payload.dashboard.installation_summary.by_version]);
  const filteredPayload = useMemo(() => filterPayload(payload, filter), [payload, filter]);

  async function runAction(successMessage: string, action: () => Promise<unknown>, refresh = true) {
    setWorking(true);
    try {
      const result = await action();
      setNotice(successMessage);
      if (refresh) {
        await refreshData();
      }
      return result;
    } catch (err) {
      setError(errorMessage(err));
      return null;
    } finally {
      setWorking(false);
    }
  }

  async function copyText(text: string, labelText = '内容') {
    await navigator.clipboard.writeText(text);
    setNotice(`${labelText}已复制`);
  }

  const context: RenderContext = {
    section: activeSection,
    payload: filteredPayload,
    rawPayload: payload,
    loading,
    working,
    versionCount,
    filter,
    setFilter,
    setActiveSection,
    setLicenseModalOpen,
    setDetail,
    copyText,
    runAction,
  };

  if (authChecking) return <AuthLoading label="正在验证云授权后台身份" />;
  if (!currentUser) return <CloudLogin form={loginForm} loading={authWorking} error={authError} onFinish={submitLogin} />;

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: antdTheme.darkAlgorithm,
        token: {
          borderRadius: 6,
          colorBgLayout: '#0b1118',
          colorBgContainer: '#141e27',
          colorBgElevated: '#18242e',
          colorBorder: '#2b3945',
          colorBorderSecondary: '#22303b',
          colorPrimary: '#2dd4bf',
          colorLink: '#60a5fa',
          colorSuccess: '#34d399',
          colorWarning: '#fbbf24',
          colorError: '#fb7185',
          colorText: '#f1f5f9',
          colorTextSecondary: '#a9b5c1',
          controlHeight: 34,
          fontSize: 14,
          fontFamily: 'Inter, PingFang SC, Microsoft YaHei, system-ui, sans-serif',
        },
      }}
    >
      <Layout className="shell">
        <Layout.Sider width={216} className="sider">
          <div className="brand">
            <span className="brand-mark">C</span>
            <span className="brand-copy">
              <strong>SmartOps</strong>
              <small>云授权后台</small>
            </span>
          </div>
          <Menu
            mode="inline"
            selectedKeys={[activeSection]}
            onClick={({ key }) => setActiveSection(key as CloudSection)}
            items={[
              { key: 'overview', icon: <BarChart3 size={17} />, label: '总览' },
              { key: 'customers', icon: <Building2 size={17} />, label: '客户伙伴' },
              { key: 'licenses', icon: <FileKey2 size={17} />, label: '许可证' },
              { key: 'installations', icon: <RadioTower size={17} />, label: '安装实例' },
              { key: 'models', icon: <Bot size={17} />, label: '模型管理' },
              { key: 'gateway', icon: <SlidersHorizontal size={17} />, label: '模型网关' },
              { key: 'packages', icon: <PackageCheck size={17} />, label: '发布包' },
              { key: 'audit', icon: <ScrollText size={17} />, label: '云端审计' },
            ]}
          />
        </Layout.Sider>
        <Layout>
          <Layout.Header className="header">
            <div className="header-copy">
              <Typography.Text className="header-kicker">当前模块</Typography.Text>
              <Typography.Title level={4}>{cloudSectionText[activeSection]}</Typography.Title>
            </div>
            <div className="header-tools">
              <Space className="header-signals" wrap>
                <Badge status={error ? 'warning' : 'success'} text={error ? '授权服务需检查' : '授权服务在线'} />
                <Tag color="blue">包签名已启用</Tag>
                <Tag color="blue">版本数：{versionCount}</Tag>
              </Space>
              <Space>
                <Tag icon={<ShieldCheck size={13} />} color="cyan">{currentUser.role_label}</Tag>
                <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={refreshData}>刷新</Button>
                <Button icon={<Boxes size={16} />} onClick={() => setDetail({ title: '发布通道', content: renderInstallCommand(copyText) })}>发布通道</Button>
                <Button icon={<LogOut size={16} />} onClick={signOut}>退出</Button>
              </Space>
            </div>
          </Layout.Header>
          <Layout.Content className="content">
            {error ? <Alert className="top-alert" type="warning" showIcon closable message="操作提示" description={error} onClose={() => setError(null)} /> : null}
            {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
            {renderCloudSection(context)}
          </Layout.Content>
        </Layout>
      </Layout>

      <Drawer title={detail?.title} width={640} open={Boolean(detail)} onClose={() => setDetail(null)}>
        {detail?.content}
      </Drawer>

      <Modal title="创建许可证" open={licenseModalOpen} confirmLoading={working} onCancel={() => setLicenseModalOpen(false)} onOk={() => licenseForm.submit()} okText="创建" cancelText="取消">
        <Form
          form={licenseForm}
          layout="vertical"
          initialValues={{
            max_assets: 100,
            expires_in_days: 365,
            enabled_features: ['collection', 'ai_analysis', 'playbook_execution', 'weekly_report'],
            allowed_modes: ['playbook'],
          }}
          onFinish={(values) => runAction('许可证已创建', async () => {
            const created = await apiJson('/api/cloud/licenses', postBody(values));
            setDetail({ title: '新许可证', content: <JsonView data={created} /> });
            return created;
          }).then((result) => {
            if (!result) return;
            licenseForm.resetFields();
            setLicenseModalOpen(false);
          })}
        >
          <Form.Item name="customer_id" label="客户 ID" rules={[{ required: true, message: '请输入客户 ID' }]}><Input placeholder="customer_demo" /></Form.Item>
          <Form.Item name="partner_id" label="伙伴 ID" rules={[{ required: true, message: '请输入伙伴 ID' }]}><Input placeholder="partner_demo" /></Form.Item>
          <Form.Item name="max_assets" label="资产额度" rules={[{ required: true }]}><InputNumber min={1} max={500} className="full-width" /></Form.Item>
          <Form.Item name="expires_in_days" label="有效天数" rules={[{ required: true }]}><InputNumber min={1} className="full-width" /></Form.Item>
          <Form.Item name="enabled_features" label="启用功能"><Checkbox.Group options={featureOptions()} /></Form.Item>
          <Form.Item name="allowed_modes" label="允许模式"><Checkbox.Group options={[{ value: 'playbook', label: 'Playbook 模式' }]} /></Form.Item>
        </Form>
      </Modal>
    </ConfigProvider>
  );
}

type RenderContext = {
  section: CloudSection;
  payload: CloudPayload;
  rawPayload: CloudPayload;
  loading: boolean;
  working: boolean;
  versionCount: number;
  filter: string;
  setFilter: (value: string) => void;
  setActiveSection: (section: CloudSection) => void;
  setLicenseModalOpen: (open: boolean) => void;
  setDetail: (detail: { title: string; content: React.ReactNode }) => void;
  copyText: (text: string, labelText?: string) => Promise<void>;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

type CloudMetricTone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger';

type CloudMetricCardProps = {
  title: string;
  value: React.ReactNode;
  suffix?: React.ReactNode;
  hint: React.ReactNode;
  tone?: CloudMetricTone;
  loading?: boolean;
  onClick?: () => void;
};

function renderCloudHero(ctx: RenderContext) {
  const { dashboard } = ctx.payload;
  const licenseTotal = dashboard.license_count;
  const installationTotal = dashboard.installation_count;
  const lateHeartbeats = dashboard.heartbeat_summary.late;
  const usage = dashboard.asset_usage_summary.usage_percent;
  const auditCount = dashboard.recent_audit_items.length;
  return (
    <section className="cloud-hero">
      <div className="cloud-hero-main">
        <Typography.Text className="hero-kicker">SmartOps 云授权后台</Typography.Text>
        <Typography.Title level={2}>授权运营台</Typography.Title>
        <Typography.Paragraph>
          面向系统集成商统一管理客户许可证、安装实例、心跳状态、资产额度和发布通道。
        </Typography.Paragraph>
        <Space wrap>
          <Button type="primary" onClick={() => ctx.setLicenseModalOpen(true)}>创建许可证</Button>
          <Button onClick={() => ctx.setActiveSection('installations')}>查看安装实例</Button>
          <Button onClick={() => ctx.setActiveSection('packages')}>发布包</Button>
        </Space>
      </div>
      <div className="cloud-hero-side">
        <div className="hero-status-row">
          <span>客户运营</span>
          <strong>{licenseTotal}</strong>
          <small>许可证 / {installationTotal} 个安装实例</small>
        </div>
        <div className={lateHeartbeats > 0 ? 'hero-status-row is-attention' : 'hero-status-row is-calm'}>
          <span>安装健康</span>
          <strong>{lateHeartbeats}</strong>
          <small>延迟心跳实例</small>
        </div>
        <div className={usage >= 80 ? 'hero-status-row is-attention' : 'hero-status-row'}>
          <span>额度风险</span>
          <Progress percent={usage} size="small" showInfo={false} />
          <small>{dashboard.asset_usage_summary.used_assets} / {dashboard.asset_usage_summary.max_assets} 台资产</small>
        </div>
        <div className="hero-status-row is-calm">
          <span>发布安全</span>
          <strong>签名</strong>
          <small>{auditCount} 条最近云端审计</small>
        </div>
      </div>
    </section>
  );
}

function CloudMetricCard({ title, value, suffix, hint, tone = 'neutral', loading, onClick }: CloudMetricCardProps) {
  const content = (
    <>
      <span className="metric-label">{title}</span>
      <strong className="metric-value">
        {loading ? '读取中' : value}
        {suffix ? <small>{suffix}</small> : null}
      </strong>
      <span className="metric-hint">{hint}</span>
    </>
  );
  const className = `metric-card tone-${tone}${onClick ? ' is-clickable' : ''}`;
  if (onClick) {
    return <button type="button" className={`${className} as-button`} onClick={onClick} disabled={loading}>{content}</button>;
  }
  return <div className={className} aria-busy={loading}>{content}</div>;
}

function renderCloudSection(ctx: RenderContext) {
  switch (ctx.section) {
    case 'customers':
      return renderCustomers(ctx);
    case 'licenses':
      return renderLicenses(ctx);
    case 'installations':
      return renderInstallations(ctx);
    case 'models':
      return <ModelManagement />;
    case 'gateway':
      return <ModelGateway />;
    case 'packages':
      return renderPackages(ctx);
    case 'audit':
      return renderAudit(ctx);
    case 'overview':
    default:
      return renderOverview(ctx);
  }
}

function renderOverview(ctx: RenderContext) {
  const { payload, loading, versionCount } = ctx;
  return (
    <>
      {renderCloudHero(ctx)}
      <div className="summary-grid cloud-summary">
        <CloudMetricCard
          title="许可证"
          value={payload.dashboard.license_count}
          hint={`状态：${formatCountMap(payload.dashboard.license_summary.by_status)}`}
          tone="primary"
          loading={loading}
          onClick={() => ctx.setActiveSection('licenses')}
        />
        <CloudMetricCard
          title="安装实例"
          value={payload.dashboard.installation_count}
          hint={`活跃：${payload.dashboard.active_installation_count}`}
          tone="success"
          loading={loading}
          onClick={() => ctx.setActiveSection('installations')}
        />
        <CloudMetricCard
          title="活跃心跳"
          value={payload.dashboard.active_installation_count}
          hint={`延迟：${payload.dashboard.heartbeat_summary.late}`}
          tone={payload.dashboard.heartbeat_summary.late > 0 ? 'warning' : 'success'}
          loading={loading}
          onClick={() => ctx.setActiveSection('installations')}
        />
        <CloudMetricCard
          title="资产额度"
          value={payload.dashboard.asset_usage_summary.used_assets}
          suffix={`/ ${payload.dashboard.asset_usage_summary.max_assets}`}
          hint={`使用率：${payload.dashboard.asset_usage_summary.usage_percent}%`}
          tone={payload.dashboard.asset_usage_summary.usage_percent >= 80 ? 'warning' : 'neutral'}
          loading={loading}
          onClick={() => ctx.setActiveSection('licenses')}
        />
        <CloudMetricCard
          title="心跳记录"
          value={payload.dashboard.heartbeat_count}
          hint="安装实例上报链路"
          tone="neutral"
          loading={loading}
          onClick={() => ctx.setActiveSection('audit')}
        />
        <CloudMetricCard
          title="中心版本"
          value={versionCount}
          hint={`分布：${formatCountMap(payload.dashboard.installation_summary.by_version)}`}
          tone="primary"
          loading={loading}
          onClick={() => ctx.setActiveSection('packages')}
        />
      </div>
      <section className="workbench">
        <Card title="资产额度使用" size="small" loading={loading} extra={<Button size="small" onClick={() => ctx.setActiveSection('licenses')}>查看许可证</Button>}>
          <Space direction="vertical" className="full-width" size={14}>
            <Progress percent={payload.dashboard.asset_usage_summary.usage_percent} size="small" />
            <div className="metric-strip">
              <span>已用资产：{payload.dashboard.asset_usage_summary.used_assets}</span>
              <span>总额度：{payload.dashboard.asset_usage_summary.max_assets}</span>
              <span>许可证状态：{formatCountMap(payload.dashboard.license_summary.by_status)}</span>
            </div>
          </Space>
        </Card>
        <Card title="安装健康" size="small" loading={loading} extra={<Button size="small" onClick={() => ctx.setActiveSection('installations')}>查看安装实例</Button>}>
          <div className="health-grid">
            <div><span>活跃</span><strong>{payload.dashboard.heartbeat_summary.active}</strong></div>
            <div><span>延迟</span><strong>{payload.dashboard.heartbeat_summary.late}</strong></div>
            <div><span>版本</span><strong>{formatCountMap(payload.dashboard.installation_summary.by_version)}</strong></div>
          </div>
        </Card>
      </section>
      <section className="overview-table-stack">
        {renderLicenseTable(ctx)}
        {renderInstallationTable(ctx)}
      </section>
      <section className="single-panel">{renderAuditTable(ctx)}</section>
    </>
  );
}

function renderCustomers(ctx: RenderContext) {
  const rows = buildCustomerRows(ctx.payload);
  return (
    <>
      <PageActions>
        <Input.Search placeholder="筛选客户或伙伴" allowClear value={ctx.filter} onChange={(event) => ctx.setFilter(event.target.value)} className="toolbar-search" />
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={ctx.loading}><Statistic title="客户/伙伴" value={rows.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="许可证" value={ctx.payload.licenses.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="安装实例" value={ctx.payload.installations.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="资产额度" value={sum(rows.map((row) => row.max_assets))} /></Card>
      </div>
      <section className="single-panel">
        <Card title="客户/伙伴视角" size="small" loading={ctx.loading}>
          <Table
            rowKey={(row) => `${row.customer_id}-${row.partner_id}`}
            size="small"
            pagination={false}
            dataSource={rows}
            columns={[
              { title: '客户 ID', dataIndex: 'customer_id' },
              { title: '伙伴 ID', dataIndex: 'partner_id' },
              { title: '许可证', dataIndex: 'license_count' },
              { title: '资产额度', dataIndex: 'max_assets' },
              { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              { title: '操作', render: (_, row: CustomerRow) => <Button size="small" onClick={() => ctx.setDetail({ title: `客户详情：${row.customer_id}`, content: <JsonView data={row} /> })}>查看详情</Button> },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderLicenses(ctx: RenderContext) {
  return (
    <>
      <PageActions>
        <Input.Search placeholder="筛选许可证/客户/伙伴" allowClear value={ctx.filter} onChange={(event) => ctx.setFilter(event.target.value)} className="toolbar-search" />
        <Button type="primary" icon={<Plus size={16} />} onClick={() => ctx.setLicenseModalOpen(true)}>创建许可证</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={ctx.loading}><Statistic title="许可证" value={ctx.payload.licenses.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="有效许可证" value={countWhere(ctx.payload.licenses, (row) => row.status === 'active')} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="资产额度" value={sum(ctx.payload.licenses.map((row) => row.max_assets))} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="安装实例" value={ctx.payload.installations.length} /></Card>
      </div>
      <section className="single-panel">{renderLicenseTable(ctx)}</section>
    </>
  );
}

function renderInstallations(ctx: RenderContext) {
  return (
    <>
      <PageActions>
        <Input.Search placeholder="筛选安装实例/客户/伙伴" allowClear value={ctx.filter} onChange={(event) => ctx.setFilter(event.target.value)} className="toolbar-search" />
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={ctx.loading}><Statistic title="安装实例" value={ctx.payload.installations.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="活跃心跳" value={ctx.payload.dashboard.active_installation_count} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="延迟心跳" value={ctx.payload.dashboard.heartbeat_summary.late} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="中心版本" value={ctx.versionCount} /></Card>
      </div>
      <section className="single-panel">{renderInstallationTable(ctx)}</section>
    </>
  );
}

function renderPackages(ctx: RenderContext) {
  const command = installCommand();
  return (
    <section className="workbench">
      <Card title="版本分布" size="small" loading={ctx.loading}>
        <Table rowKey="name" size="small" pagination={false} dataSource={countRows(ctx.payload.dashboard.installation_summary.by_version)} columns={countColumns('版本')} />
      </Card>
      <Card title="发布状态" size="small" loading={ctx.loading}>
        <div className="health-grid">
          <div><span>包签名</span><strong>已启用</strong></div>
          <div><span>版本数</span><strong>{ctx.versionCount}</strong></div>
          <div><span>安装实例</span><strong>{ctx.payload.installations.length}</strong></div>
        </div>
        <Typography.Paragraph className="code-block">{command}</Typography.Paragraph>
        <Button icon={<ClipboardCopy size={16} />} onClick={() => ctx.copyText(command, '安装命令')}>复制安装命令</Button>
      </Card>
    </section>
  );
}

function renderAudit(ctx: RenderContext) {
  return (
    <>
      <PageActions>
        <Input.Search placeholder="筛选审计事件" allowClear value={ctx.filter} onChange={(event) => ctx.setFilter(event.target.value)} className="toolbar-search" />
        <Button onClick={() => ctx.copyText(JSON.stringify(ctx.payload.dashboard.recent_audit_items, null, 2), '审计记录')}>导出/复制</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={ctx.loading}><Statistic title="审计记录" value={ctx.payload.dashboard.recent_audit_items.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="许可证" value={ctx.payload.licenses.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="安装实例" value={ctx.payload.installations.length} /></Card>
        <Card size="small" loading={ctx.loading}><Statistic title="心跳记录" value={ctx.payload.dashboard.heartbeat_count} /></Card>
      </div>
      <section className="single-panel">{renderAuditTable(ctx)}</section>
    </>
  );
}

function renderLicenseTable(ctx: RenderContext) {
  return (
    <Card title="许可证运营" size="small" loading={ctx.loading}>
      <Table
        rowKey="license_id"
        size="small"
        pagination={false}
        dataSource={ctx.payload.licenses}
        columns={[
          { title: '客户 ID', dataIndex: 'customer_id' },
          { title: '伙伴 ID', dataIndex: 'partner_id' },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
          { title: '资产额度', dataIndex: 'max_assets' },
          { title: '到期时间', dataIndex: 'expires_at', render: formatTime },
          {
            title: '操作',
            render: (_, row: LicenseRow) => (
              <Space size={6}>
                <Tooltip title="查看许可证详情"><Button aria-label="查看许可证详情" size="small" type="text" icon={<FileKey2 size={16} />} onClick={() => ctx.setDetail({ title: `许可证详情：${row.license_id}`, content: <JsonView data={row} /> })} /></Tooltip>
                <Tooltip title="配置模型路由授权"><Button aria-label="配置模型路由授权" size="small" type="text" icon={<SlidersHorizontal size={16} />} onClick={() => ctx.setDetail({ title: `模型路由授权：${row.license_id}`, content: <LicenseModelAccess licenseId={row.license_id} /> })} /></Tooltip>
                <Button size="small" onClick={() => ctx.copyText(row.license_id, '许可证 ID')}>复制</Button>
              </Space>
            ),
          },
        ]}
      />
    </Card>
  );
}

function renderInstallationTable(ctx: RenderContext) {
  return (
    <Card title="安装实例" size="small" loading={ctx.loading}>
      <Table
        rowKey="installation_id"
        size="small"
        pagination={false}
        dataSource={ctx.payload.installations}
        columns={[
          { title: '安装实例', dataIndex: 'installation_id' },
          { title: '客户 ID', dataIndex: 'customer_id' },
          { title: '伙伴 ID', dataIndex: 'partner_id' },
          { title: '中心版本', dataIndex: 'center_version' },
          { title: '资产数', dataIndex: 'asset_count' },
          { title: '心跳', dataIndex: 'heartbeat_status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
          {
            title: '操作',
            render: (_, row: InstallationRow) => (
              <Space size={6}>
                <Button size="small" onClick={() => ctx.setDetail({ title: `安装详情：${row.installation_id}`, content: <JsonView data={row} /> })}>查看详情</Button>
                <Button size="small" onClick={() => ctx.copyText(row.installation_id, '安装实例 ID')}>复制</Button>
              </Space>
            ),
          },
        ]}
      />
    </Card>
  );
}

function renderAuditTable(ctx: RenderContext) {
  return (
    <Card title="最近云端审计" size="small" loading={ctx.loading}>
      <Table
        rowKey="audit_id"
        size="small"
        pagination={false}
        dataSource={ctx.payload.dashboard.recent_audit_items}
        columns={[
          { title: '事件', dataIndex: 'event_type', render: (value: string) => label(eventText, value) },
          { title: '时间', dataIndex: 'created_at', render: formatTime },
          { title: '详情', dataIndex: 'payload', render: (value: Record<string, unknown>) => formatPayload(value) },
          { title: '操作', render: (_, row: CloudOverview['recent_audit_items'][number]) => <Button size="small" onClick={() => ctx.setDetail({ title: `审计详情：${row.audit_id}`, content: <JsonView data={row} /> })}>查看详情</Button> },
        ]}
      />
    </Card>
  );
}

function PageActions({ children }: { children: React.ReactNode }) {
  return <div className="page-actions"><Space wrap>{children}</Space></div>;
}

function JsonView({ data }: { data: unknown }) {
  return <pre className="code-block">{JSON.stringify(data, null, 2)}</pre>;
}

function renderInstallCommand(copyText: (text: string, labelText?: string) => Promise<void>) {
  const command = installCommand();
  return (
    <Space direction="vertical" size={12} className="full-width">
      <Typography.Paragraph>给系统集成商的默认安装命令：</Typography.Paragraph>
      <pre className="code-block">{command}</pre>
      <Button icon={<ClipboardCopy size={16} />} onClick={() => copyText(command, '安装命令')}>复制安装命令</Button>
    </Space>
  );
}

async function fetchItems<T>(url: string): Promise<T[]> {
  const payload = await apiJson<{ items: T[] }>(url);
  return payload.items;
}

async function apiJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = `请求失败：${response.status}`;
    try {
      const body = await response.json();
      detail = String(body.detail || detail);
    } catch {
      // Keep status-based detail.
    }
    if (response.status === 401 && url !== '/api/auth/login') window.dispatchEvent(new Event('smartops-auth-expired'));
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

function postBody(body: unknown): RequestInit {
  return { method: "POST", headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function filterPayload(payload: CloudPayload, filter: string): CloudPayload {
  const keyword = filter.trim().toLowerCase();
  if (!keyword) return payload;
  const contains = (value: unknown) => String(value ?? '').toLowerCase().includes(keyword);
  return {
    dashboard: {
      ...payload.dashboard,
      recent_audit_items: payload.dashboard.recent_audit_items.filter((item) => contains(item.event_type) || contains(JSON.stringify(item.payload))),
    },
    licenses: payload.licenses.filter((item) => contains(item.license_id) || contains(item.customer_id) || contains(item.partner_id) || contains(item.status)),
    installations: payload.installations.filter((item) => contains(item.installation_id) || contains(item.customer_id) || contains(item.partner_id) || contains(item.center_version)),
  };
}

function buildCustomerRows(payload: CloudPayload): CustomerRow[] {
  const rows = new Map<string, CustomerRow>();
  for (const license of payload.licenses) {
    const key = `${license.customer_id}-${license.partner_id}`;
    const current = rows.get(key);
    if (current) {
      current.license_count += 1;
      current.max_assets += license.max_assets;
      if (license.status === 'active') current.status = 'active';
    } else {
      rows.set(key, { customer_id: license.customer_id, partner_id: license.partner_id, license_count: 1, max_assets: license.max_assets, status: license.status });
    }
  }
  return Array.from(rows.values());
}

function featureOptions() {
  return Object.entries(featureText).map(([value, labelText]) => ({ value, label: labelText }));
}

function countRows(value?: CountMap) {
  return Object.entries(value ?? {}).map(([name, count]) => ({ name, count }));
}

function countColumns(title: string) {
  return [
    { title, dataIndex: 'name' },
    { title: '数量', dataIndex: 'count' },
  ];
}

function countWhere<T>(items: T[], predicate: (item: T) => boolean) {
  return items.filter(predicate).length;
}

function sum(values: number[]) {
  return values.reduce((total, value) => total + value, 0);
}

function formatCountMap(value?: CountMap) {
  if (!value || Object.keys(value).length === 0) return '暂无';
  return Object.entries(value).map(([key, count]) => `${label(statusText, key)} ${count}`).join('，');
}

function label(map: Record<string, string>, value?: string | null) {
  if (!value) return '未知';
  return map[value] ?? value;
}

function statusColor(value?: string) {
  if (value === 'active') return 'green';
  if (value === 'trial' || value === 'activated' || value === 'late') return 'gold';
  if (value === 'expired' || value === 'disabled') return 'red';
  return 'default';
}

function formatTime(value?: string | null) {
  if (!value) return '-';
  return new Date(value).toLocaleString('zh-CN', { hour12: false });
}

function formatPayload(value: Record<string, unknown>) {
  const entries = Object.entries(value);
  if (entries.length === 0) return '无';
  return entries.map(([key, item]) => `${key}: ${String(item)}`).join('，');
}

function installCommand() {
  const cloudUrl = typeof window !== 'undefined' ? window.location.origin : 'https://你的云授权后台地址';
  return [
    '# 先从云授权后台下载 smartops-commercial-v1-online-*.tar.gz 到客户现场服务器',
    'tar -xzf smartops-commercial-v1-online-*.tar.gz',
    'cd smartops-commercial-v1',
    'cp deploy/docker-compose/.env.example deploy/docker-compose/.env',
    `printf '\\nSMARTOPS_CLOUD_URL=${cloudUrl}\\nSMARTOPS_LICENSE_KEY=你的许可证Key\\n' >> deploy/docker-compose/.env`,
    'scripts/install.sh',
    'scripts/migrate.sh',
  ].join('\n');
}

function errorMessage(err: unknown) {
  return err instanceof Error ? err.message : '操作失败';
}

function AuthLoading({ label: labelText }: { label: string }) {
  return <div className="auth-shell"><div className="auth-loading"><span className="brand-mark">C</span><Typography.Text>{labelText}</Typography.Text></div></div>;
}

function CloudLogin({ form, loading, error, onFinish }: { form: FormInstance<LoginValues>; loading: boolean; error: string | null; onFinish: (values: LoginValues) => void }) {
  return (
    <ConfigProvider locale={zhCN} theme={{ algorithm: antdTheme.darkAlgorithm, token: { borderRadius: 6, colorPrimary: '#2dd4bf', colorBgLayout: '#0b1118', colorBgContainer: '#141e27', colorText: '#f1f5f9', fontFamily: 'Inter, PingFang SC, Microsoft YaHei, system-ui, sans-serif' } }}>
      <main className="auth-shell">
        <section className="auth-panel" aria-label="SmartOps 云授权后台登录">
          <div className="auth-brand"><span className="brand-mark">C</span><div><strong>SmartOps 云授权后台</strong><small>产品内部统一注册中心</small></div></div>
          <div className="auth-heading"><Typography.Title level={3}>内部管理员登录</Typography.Title><Typography.Text type="secondary">此后台仅供 SmartOps 产品运营人员使用</Typography.Text></div>
          {error ? <Alert type="error" showIcon message={error} /> : null}
          <Form form={form} layout="vertical" requiredMark={false} onFinish={onFinish}>
            <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}><Input autoComplete="username" placeholder="请输入内部管理员用户名" /></Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}><Input.Password autoComplete="current-password" placeholder="请输入密码" /></Form.Item>
            <Button type="primary" htmlType="submit" loading={loading} block>登录</Button>
          </Form>
          <Typography.Text className="auth-footnote">登录凭据由云端运行环境统一配置</Typography.Text>
        </section>
      </main>
    </ConfigProvider>
  );
}

ReactDOM.createRoot(document.getElementById('root')!).render(<App />);
