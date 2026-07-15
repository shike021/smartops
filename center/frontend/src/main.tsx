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
  Segmented,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import zhCN from 'antd/locale/zh_CN';
import type { FormInstance } from 'antd';
import {
  Activity,
  Bell,
  Bot,
  CheckCircle2,
  ClipboardCopy,
  Database,
  FileClock,
  KeyRound,
  ListChecks,
  Play,
  Plus,
  RefreshCcw,
  Server,
  LogOut,
  ShieldCheck,
} from 'lucide-react';
import './styles.css';

type CountMap = Record<string, number>;
type CenterSection = 'overview' | 'assets' | 'collection' | 'incidents' | 'approvals' | 'reports' | 'im' | 'license' | 'ai' | 'audit';
type ModalKey = 'asset' | 'credential' | 'collection' | 'approval' | 'im' | 'license' | null;
type AuthUser = { username: string; role: 'system_admin' | 'readonly_auditor'; role_label: string };
type LoginValues = { username: string; password: string };

type RecentItem = {
  type: string;
  id: string;
  title: string;
  severity?: string;
  status?: string;
  asset_ids?: string[];
  ai_summary?: string | null;
  approval_request_id?: string | null;
  approval_status?: string | null;
  playbook_id?: string | null;
  action_run_id?: string | null;
  action_status?: string | null;
  verification_status?: string | null;
  verification_summary?: string | null;
};

type OverviewData = {
  license: { status: string; reason: string; max_assets: number | null; last_heartbeat_at: string | null; enabled_features?: string[]; allowed_modes?: string[] };
  asset_summary: { total: number; limit: number | null; by_type: CountMap; by_health: CountMap };
  collection_summary: { total_runs: number; success_runs: number; failed_runs: number; health_percent: number };
  incident_summary: { total: number; open: number; by_severity: CountMap; by_status: CountMap };
  approval_summary: { total: number; pending: number; by_status: CountMap };
  action_summary: { total: number; success: number; failed: number; success_rate: number };
  loop_summary: {
    collection_runs: number;
    detected_incidents: number;
    ai_analyses: number;
    pending_approvals: number;
    executed_actions: number;
    verified_actions: number;
    audit_events: number;
  };
  recent_items: RecentItem[];
};

type AssetRow = {
  asset_id: string;
  hostname: string;
  ip: string;
  ssh_port: number;
  asset_type: string;
  os_type: string;
  credential_id?: string | null;
  tags: string[];
  health_status: string;
  created_at?: string | null;
};

type CredentialRow = {
  credential_id: string;
  name: string;
  username: string;
  auth_type: string;
};

type CollectionJobRow = {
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

type CollectionRunRow = {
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

type CollectionScheduleFormValues = {
  name: string;
  asset_ids: string[];
  template_id: string;
  scheduleMode: 'manual' | 'preset' | 'custom';
  schedulePreset?: string;
  customCron?: string;
  timezone: string;
};

type CollectionTemplate = {
  id: string;
  target_asset_types: string[];
  commands: Array<{ id: string; command: string; source_type: string; timeout: number }>;
};

type PlaybookOptionRow = {
  playbook_id: string;
  name: string;
  asset_types: string[];
  risk_level: string;
  risk_label: string;
  requires_approval: boolean;
  is_read_only: boolean;
  audit_category: string;
  safety_summary: string;
  default_params: Record<string, string | null>;
};

type IncidentRow = {
  incident_id: string;
  title: string;
  severity: string;
  status: string;
  asset_ids: string[];
  evidence: unknown[];
};

type ApprovalRow = {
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

type ActionRunRow = {
  action_run_id: string;
  approval_request_id: string;
  status: string;
  stdout?: string | null;
  stderr?: string | null;
  exit_code?: number | null;
  verification_result?: { status: string; summary: string; checks: Array<{ name: string; status: string; message: string }> };
};

type WeeklyReportRow = {
  report_id: string;
  week_start: string;
  health_score: number;
  content_markdown: string;
};

type IMChannelRow = {
  channel_id: string;
  channel_type: 'feishu' | 'dingtalk' | 'wecom';
  enabled: boolean;
  has_signing_secret: boolean;
};

type AIConfigStatus = {
  configured: boolean;
  status: string;
  provider: string;
  provider_label: string;
  credential_policy: string;
  customer_visible_secret: boolean;
  model_alias: string;
  message: string;
  test_result?: string;
};

type CenterPayload = {
  overview: OverviewData | null;
  assets: AssetRow[];
  credentials: CredentialRow[];
  collectionJobs: CollectionJobRow[];
  collectionRuns: CollectionRunRow[];
  collectionTemplates: CollectionTemplate[];
  playbooks: PlaybookOptionRow[];
  incidents: IncidentRow[];
  approvals: ApprovalRow[];
  actionRuns: ActionRunRow[];
  weeklyReports: WeeklyReportRow[];
  imChannels: IMChannelRow[];
  aiConfig: AIConfigStatus | null;
};

type PendingItem = { label: string; value: number; color: string; section: CenterSection };
type FirstUseStep = {
  key: string;
  title: string;
  description: string;
  done: boolean;
  actionLabel: string;
  action: () => void;
};

const emptyPayload: CenterPayload = {
  overview: null,
  assets: [],
  credentials: [],
  collectionJobs: [],
  collectionRuns: [],
  collectionTemplates: [],
  playbooks: [],
  incidents: [],
  approvals: [],
  actionRuns: [],
  weeklyReports: [],
  imChannels: [],
  aiConfig: null,
};

const statusText: Record<string, string> = {
  active: '有效',
  grace: '宽限期',
  read_only: '只读',
  unlicensed: '未授权',
  healthy: '健康',
  warning: '需关注',
  unknown: '未知',
  open: '未处理',
  pending: '待审批',
  approved: '已批准',
  rejected: '已拒绝',
  success: '成功',
  failed: '失败',
  partial_failure: '部分失败',
  queued: '排队中',
  running: '运行中',
  cancelled: '已取消',
};

const collectionSchedulePresets = [
  { value: '*/5 * * * *', label: '每 5 分钟' },
  { value: '0 * * * *', label: '每小时' },
  { value: '0 2 * * *', label: '每天 02:00' },
  { value: '0 9 * * 1-5', label: '工作日 09:00' },
];

const COLLECTION_RUN_POLL_INTERVAL_MS = 5_000;

const severityText: Record<string, string> = {
  critical: '严重',
  high: '高',
  medium: '中',
  low: '低',
};

const assetTypeText: Record<string, string> = {
  host_linux: 'Linux 主机',
  nginx: 'Nginx',
  caddy: 'Caddy',
};

const authTypeText: Record<string, string> = {
  password: '密码',
  private_key: '私钥',
};

const featureText: Record<string, string> = {
  collection: '采集',
  ai_analysis: 'AI 分析',
  playbook_execution: 'Playbook 执行',
  weekly_report: '周报',
  playbook: 'Playbook 模式',
};

const channelTypeText: Record<string, string> = {
  feishu: '飞书',
  dingtalk: '钉钉',
  wecom: '企业微信',
  console: '控制台审批',
};

const playbookText: Record<string, string> = {
  nginx_reload: 'Nginx 重载',
  nginx_config_test: 'Nginx 配置检测',
  caddy_reload: 'Caddy 重载',
  caddy_config_test: 'Caddy 配置检测',
};

const auditCategoryText: Record<string, string> = {
  readonly_validation: '只读验证',
  service_change: '服务变更',
  只读验证: '只读验证',
  服务变更: '服务变更',
};

const centerSectionText: Record<CenterSection, string> = {
  overview: '总览',
  assets: '资产凭据',
  collection: '采集任务',
  incidents: '事件分析',
  approvals: '审批执行',
  reports: '报告中心',
  im: '消息接入',
  license: '许可证',
  ai: 'AI 服务',
  audit: '审计日志',
};

const loopLabels: Array<[keyof OverviewData['loop_summary'], string]> = [
  ['collection_runs', '采集'],
  ['detected_incidents', '检测'],
  ['ai_analyses', 'AI 分析'],
  ['pending_approvals', '待审批'],
  ['executed_actions', '已执行'],
  ['verified_actions', '已验证'],
  ['audit_events', '审计'],
];

function App() {
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [authWorking, setAuthWorking] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [payload, setPayload] = useState<CenterPayload>(emptyPayload);
  const [activeSection, setActiveSection] = useState<CenterSection>('overview');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [modal, setModal] = useState<ModalKey>(null);
  const [selectedIncident, setSelectedIncident] = useState<IncidentRow | null>(null);
  const [detail, setDetail] = useState<{ title: string; content: React.ReactNode } | null>(null);
  const [assetForm] = Form.useForm();
  const [credentialForm] = Form.useForm();
  const [collectionForm] = Form.useForm();
  const scheduleMode = Form.useWatch('scheduleMode', collectionForm) ?? 'manual';
  const [approvalForm] = Form.useForm();
  const [imForm] = Form.useForm();
  const [licenseForm] = Form.useForm();
  const [loginForm] = Form.useForm<LoginValues>();

  async function refreshData() {
    setLoading(true);
    try {
      const [
        overview,
        assets,
        credentials,
        collectionJobs,
        collectionRuns,
        collectionTemplates,
        playbooks,
        incidents,
        approvals,
        actionRuns,
        weeklyReports,
        imChannels,
        aiConfig,
      ] = await Promise.all([
        apiJson<OverviewData>('/api/dashboard'),
        fetchItems<AssetRow>('/api/assets'),
        fetchItems<CredentialRow>('/api/credentials'),
        fetchItems<CollectionJobRow>('/api/collection/jobs'),
        fetchItems<CollectionRunRow>('/api/collection/runs'),
        fetchItems<CollectionTemplate>('/api/collection/templates'),
        fetchItems<PlaybookOptionRow>('/api/playbooks'),
        fetchItems<IncidentRow>('/api/incidents'),
        fetchItems<ApprovalRow>('/api/approvals'),
        fetchItems<ActionRunRow>('/api/action-runs'),
        fetchItems<WeeklyReportRow>('/api/reports/weekly'),
        fetchItems<IMChannelRow>('/api/im/channels'),
        apiJson<AIConfigStatus>('/api/ai/config'),
      ]);
      setPayload({ overview, assets, credentials, collectionJobs, collectionRuns, collectionTemplates, playbooks, incidents, approvals, actionRuns, weeklyReports, imChannels, aiConfig });
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const hasActiveRun = payload.collectionRuns.some(
      (run) => run.status === 'queued' || run.status === 'running',
    );
    if (activeSection !== 'collection' || !hasActiveRun) return undefined;

    let cancelled = false;
    let timer: number | undefined;
    const pollCollectionRuns = async () => {
      try {
        const collectionRuns = await fetchItems<CollectionRunRow>('/api/collection/runs');
        if (!cancelled) setPayload((current) => ({ ...current, collectionRuns }));
      } catch {
        if (!cancelled) setError('运行状态刷新失败，请稍后重试');
      } finally {
        if (!cancelled) timer = window.setTimeout(pollCollectionRuns, COLLECTION_RUN_POLL_INTERVAL_MS);
      }
    };
    timer = window.setTimeout(pollCollectionRuns, COLLECTION_RUN_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [activeSection, payload.collectionRuns]);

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
    setPayload(emptyPayload);
  }

  const overview = payload.overview;
  const pendingItems = useMemo(() => buildPendingItems(overview), [overview]);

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

  function openApprovalModal(incident: IncidentRow) {
    setSelectedIncident(incident);
    approvalForm.setFieldsValue({
      playbook_id: defaultPlaybookForIncident(incident),
      risk_level: 'R1',
      channel_id: 'console',
      approval_group: '运维审批组',
      asset_id: incident.asset_ids[0],
    });
    setModal('approval');
  }

  if (authChecking) return <AuthLoading label="正在验证本地中心身份" />;
  if (!currentUser) {
    return <CenterLogin form={loginForm} loading={authWorking} error={authError} onFinish={submitLogin} />;
  }

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          borderRadius: 6,
          colorBgLayout: '#f5f7f9',
          colorBorder: '#dce3e8',
          colorBorderSecondary: '#edf1f4',
          colorPrimary: '#0f766e',
          colorLink: '#2563eb',
          colorSuccess: '#16835b',
          colorWarning: '#d97706',
          colorError: '#dc2626',
          colorText: '#17212b',
          colorTextSecondary: '#52606d',
          controlHeight: 34,
          fontSize: 14,
          fontFamily: 'Inter, PingFang SC, Microsoft YaHei, system-ui, sans-serif',
        },
      }}
    >
      <Layout className="shell">
        <Layout.Sider width={216} className="sider">
          <div className="brand">
            <span className="brand-mark">S</span>
            <span className="brand-copy">
              <strong>SmartOps</strong>
              <small>本地中心</small>
            </span>
          </div>
          <Menu
            mode="inline"
            selectedKeys={[activeSection]}
            onClick={({ key }) => setActiveSection(key as CenterSection)}
            items={[
              { key: 'overview', icon: <Activity size={17} />, label: '总览' },
              { key: 'assets', icon: <Server size={17} />, label: '资产凭据' },
              { key: 'collection', icon: <Database size={17} />, label: '采集任务' },
              { key: 'incidents', icon: <Bell size={17} />, label: '事件分析' },
              { key: 'approvals', icon: <CheckCircle2 size={17} />, label: '审批执行' },
              { key: 'reports', icon: <ListChecks size={17} />, label: '报告中心' },
              { key: 'im', icon: <Bell size={17} />, label: '消息接入' },
              { key: 'license', icon: <KeyRound size={17} />, label: '许可证' },
              { key: 'ai', icon: <Bot size={17} />, label: 'AI 服务' },
              { key: 'audit', icon: <FileClock size={17} />, label: '审计日志' },
            ]}
          />
        </Layout.Sider>
        <Layout>
          <Layout.Header className="header">
            <div className="header-copy">
              <Typography.Text className="header-kicker">当前模块</Typography.Text>
              <Typography.Title level={4}>{centerSectionText[activeSection]}</Typography.Title>
            </div>
            <div className="header-tools">
              <Space className="header-signals" wrap>
                <Badge status={overview?.license.status === 'active' ? 'success' : 'warning'} text={`授权：${label(statusText, overview?.license.status)}`} />
                <Tag color="blue">资产额度：{overview?.asset_summary.total ?? 0} / {overview?.asset_summary.limit ?? overview?.license.max_assets ?? '-'}</Tag>
                <Tag color="green">数据策略：受控原始数据</Tag>
              </Space>
              <Space>
                <Tag icon={<ShieldCheck size={13} />} color={currentUser.role === 'system_admin' ? 'green' : 'gold'}>{currentUser.role_label}</Tag>
                <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={refreshData}>刷新</Button>
                <Button icon={<LogOut size={16} />} onClick={signOut}>退出</Button>
              </Space>
            </div>
          </Layout.Header>
          <Layout.Content className="content">
            {currentUser.role === 'readonly_auditor' ? <Alert className="top-alert" type="info" showIcon message="当前为只读审计模式" description="可以查看全部运维数据和审计记录，但不能新增、审批、执行或修改配置。" /> : null}
            {error ? <Alert className="top-alert" type="warning" showIcon closable message="操作提示" description={error} onClose={() => setError(null)} /> : null}
            {notice ? <Alert className="top-alert" type="success" showIcon closable message={notice} onClose={() => setNotice(null)} /> : null}
            {renderCenterSection({
              section: activeSection,
              payload,
              loading,
              working,
              pendingItems,
              setActiveSection,
              setModal,
              setDetail,
              copyText,
              runAction,
              openApprovalModal,
            })}
          </Layout.Content>
        </Layout>
      </Layout>

      <Drawer title={detail?.title} width={640} open={Boolean(detail)} onClose={() => setDetail(null)}>
        {detail?.content}
      </Drawer>

      <Modal title="新增资产" open={modal === 'asset'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => assetForm.submit()} okText="保存" cancelText="取消">
        <Form form={assetForm} layout="vertical" onFinish={async (values) => {
          const result = await runAction('资产已创建', () => apiJson('/api/assets', postBody({ ...values, tags: splitTags(values.tags) })));
          if (!result) return;
          assetForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="hostname" label="主机名" rules={[{ required: true, message: '请输入主机名' }]}><Input placeholder="nginx-prod-01" /></Form.Item>
          <Form.Item name="ip" label="IP 地址" rules={[{ required: true, message: '请输入 IP 地址' }]}><Input placeholder="10.0.0.10" /></Form.Item>
          <Form.Item name="ssh_port" label="SSH 端口" initialValue={22} rules={[{ required: true, message: '请输入 SSH 端口' }]}><InputNumber min={1} max={65535} style={{ width: '100%' }} /></Form.Item>
          <Form.Item name="asset_type" label="资产类型" initialValue="nginx"><Select options={assetOptions()} /></Form.Item>
          <Form.Item name="os_type" label="系统类型" initialValue="linux"><Input /></Form.Item>
          <Form.Item name="credential_id" label="凭据"><Select allowClear options={payload.credentials.map((item) => ({ value: item.credential_id, label: `${item.name} (${item.username})` }))} /></Form.Item>
          <Form.Item name="tags" label="标签"><Input placeholder="生产, Nginx" /></Form.Item>
        </Form>
      </Modal>

      <Modal title="新增凭据" open={modal === 'credential'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => credentialForm.submit()} okText="保存" cancelText="取消">
        <Form form={credentialForm} layout="vertical" onFinish={async (values) => {
          const result = await runAction('凭据已创建', () => apiJson('/api/credentials', postBody(values)));
          if (!result) return;
          credentialForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="name" label="凭据名称" rules={[{ required: true, message: '请输入凭据名称' }]}><Input placeholder="生产 SSH 凭据" /></Form.Item>
          <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}><Input placeholder="root" /></Form.Item>
          <Form.Item name="auth_type" label="认证方式" initialValue="password"><Select options={[{ value: 'password', label: '密码' }, { value: 'private_key', label: '私钥' }]} /></Form.Item>
          <Form.Item name="secret_ref" label="密钥/引用" rules={[{ required: true, message: '请输入密钥或引用' }]}><Input.Password placeholder="仅用于当前本地中心加密保存" /></Form.Item>
        </Form>
      </Modal>

      <Modal title="新建采集任务" open={modal === 'collection'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => collectionForm.submit()} okText="保存" cancelText="取消">
        <Form form={collectionForm} layout="vertical" onFinish={async (values) => {
          const schedule = resolveCollectionSchedule(values);
          const result = await runAction('采集任务已创建', () => apiJson('/api/collection/jobs', postBody({
            name: values.name,
            asset_ids: values.asset_ids,
            template_id: values.template_id,
            schedule,
            timezone: values.timezone,
          })));
          if (!result) return;
          collectionForm.resetFields();
          setModal(null);
        }} initialValues={{ scheduleMode: 'manual', schedulePreset: '0 * * * *', timezone: 'Asia/Shanghai' }}>
          <Form.Item name="name" label="任务名称" rules={[{ required: true, message: '请输入任务名称' }]}><Input placeholder="Nginx 基础采集" /></Form.Item>
          <Form.Item name="asset_ids" label="目标资产" rules={[{ required: true, message: '请选择资产' }]}><Select mode="multiple" options={payload.assets.map((item) => ({ value: item.asset_id, label: `${item.hostname} (${item.ip})` }))} /></Form.Item>
          <Form.Item name="template_id" label="采集模板" rules={[{ required: true, message: '请选择模板' }]}><Select options={payload.collectionTemplates.map((item) => ({ value: item.id, label: `${item.id} / ${item.target_asset_types.join(', ')}` }))} /></Form.Item>
          <Form.Item name="scheduleMode" label="运行方式">
            <Segmented block options={[
              { value: 'manual', label: '手动运行' },
              { value: 'preset', label: '常用计划' },
              { value: 'custom', label: '自定义 Cron' },
            ]} />
          </Form.Item>
          {scheduleMode === 'preset' ? (
            <Form.Item name="schedulePreset" label="执行频率" rules={[{ required: true, message: '请选择常用计划' }]}>
              <Select options={collectionSchedulePresets} />
            </Form.Item>
          ) : null}
          {scheduleMode === 'custom' ? (
            <Form.Item name="customCron" label="五段 Cron" rules={[{ validator: validateCronExpression }]}>
              <Input placeholder="分 时 日 月 周，例如 */15 * * * *" />
            </Form.Item>
          ) : null}
          {scheduleMode !== 'manual' ? (
            <Form.Item name="timezone" label="时区" rules={[{ required: true, message: '请选择时区' }]}>
              <Select options={[
                { value: 'Asia/Shanghai', label: 'Asia/Shanghai（中国标准时间）' },
                { value: 'UTC', label: 'UTC' },
                { value: 'Asia/Tokyo', label: 'Asia/Tokyo' },
                { value: 'Europe/London', label: 'Europe/London' },
                { value: 'America/New_York', label: 'America/New_York' },
              ]} />
            </Form.Item>
          ) : null}
        </Form>
      </Modal>

      <Modal title="新增 IM 交互通道" open={modal === 'im'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => imForm.submit()} okText="保存" cancelText="取消">
        <Form form={imForm} layout="vertical" initialValues={{ channel_type: 'feishu', enabled: true }} onFinish={async (values) => {
          const result = await runAction('IM 交互通道已创建', () => apiJson('/api/im/channels', postBody(values)));
          if (!result) return;
          imForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="channel_type" label="接入方式" rules={[{ required: true, message: '请选择接入方式' }]}>
            <Select options={[
              { value: 'feishu', label: '飞书' },
              { value: 'dingtalk', label: '钉钉' },
              { value: 'wecom', label: '企业微信' },
            ]} />
          </Form.Item>
          <Form.Item name="webhook_url" label="Webhook 地址" rules={[{ required: true, message: '请输入 Webhook 地址' }]}>
            <Input.Password placeholder="粘贴群机器人 Webhook 地址，本地中心加密保存" />
          </Form.Item>
          <Form.Item name="signing_secret" label="签名密钥">
            <Input.Password placeholder="飞书/钉钉开启签名校验时填写，企业微信可留空" />
          </Form.Item>
          <Form.Item name="enabled" valuePropName="checked"><Checkbox>启用通道</Checkbox></Form.Item>
        </Form>
      </Modal>

      <Modal title="发起审批" open={modal === 'approval'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => approvalForm.submit()} okText="提交" cancelText="取消">
        <Form form={approvalForm} layout="vertical" onFinish={(values) => {
          const body = { playbook_id: values.playbook_id, risk_level: 'R1', channel_id: values.channel_id, approval_group: values.approval_group, params: { asset_id: values.asset_id } };
          return runAction('审批已发起', () => apiJson(`/api/incidents/${selectedIncident?.incident_id}/approval-requests`, postBody(body))).then((result) => {
            if (!result) return;
            approvalForm.resetFields();
            setModal(null);
          });
        }}>
          <Form.Item label="事件"><Input value={selectedIncident?.title} disabled /></Form.Item>
          <Form.Item name="playbook_id" label="执行剧本" rules={[{ required: true, message: '请选择执行剧本' }]}>
            <Select options={payload.playbooks.map((item) => ({ value: item.playbook_id, label: `${playbookName(item)} · ${item.risk_label} · ${playbookAuditCategory(item)}` }))} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(previous, current) => previous.playbook_id !== current.playbook_id}>
            {({ getFieldValue }) => renderPlaybookSafetyNote(payload.playbooks.find((item) => item.playbook_id === getFieldValue('playbook_id')))}
          </Form.Item>
          <Form.Item name="asset_id" label="目标资产" rules={[{ required: true, message: '请选择资产' }]}><Select options={payload.assets.map((item) => ({ value: item.asset_id, label: `${item.hostname} (${item.ip})` }))} /></Form.Item>
          <Form.Item name="channel_id" label="审批通道" rules={[{ required: true, message: '请选择审批通道' }]}><Select options={buildChannelOptions(payload.imChannels)} /></Form.Item>
          <Form.Item name="approval_group" label="审批组" rules={[{ required: true }]}><Input /></Form.Item>
        </Form>
      </Modal>

      <Modal title="激活许可证" open={modal === 'license'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => licenseForm.submit()} okText="激活" cancelText="取消">
        <Form form={licenseForm} layout="vertical" initialValues={{ machine_fingerprint_hash: 'landui-smartops', center_version: '0.1.0', asset_count: payload.assets.length }} onFinish={async (values) => {
          const result = await runAction('许可证已激活', () => apiJson('/api/license/activate-key', postBody(values)));
          if (!result) return;
          licenseForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="license_key" label="许可证 Key" rules={[{ required: true, message: '请输入许可证 Key' }]}><Input.Password /></Form.Item>
          <Form.Item name="machine_fingerprint_hash" label="机器指纹" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="center_version" label="中心版本" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="asset_count" label="资产数"><Input type="number" /></Form.Item>
        </Form>
      </Modal>
    </ConfigProvider>
  );
}

type RenderContext = {
  section: CenterSection;
  payload: CenterPayload;
  loading: boolean;
  working: boolean;
  pendingItems: PendingItem[];
  setActiveSection: (section: CenterSection) => void;
  setModal: (modal: ModalKey) => void;
  setDetail: (detail: { title: string; content: React.ReactNode }) => void;
  copyText: (text: string, labelText?: string) => Promise<void>;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
  openApprovalModal: (incident: IncidentRow) => void;
};

type MetricTone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger';

type MetricCardProps = {
  title: string;
  value: React.ReactNode;
  suffix?: React.ReactNode;
  hint: React.ReactNode;
  tone?: MetricTone;
  loading?: boolean;
  onClick?: () => void;
};

function renderCommandHero(ctx: RenderContext) {
  const overview = ctx.payload.overview;
  const highRisk = overview?.incident_summary.by_severity.high ?? 0;
  const pendingApproval = overview?.approval_summary.pending ?? 0;
  const failedActions = overview?.action_summary.failed ?? 0;
  const focusCount = highRisk + pendingApproval + failedActions;
  const assetTotal = overview?.asset_summary.total ?? 0;
  const assetLimit = overview?.asset_summary.limit ?? overview?.license.max_assets ?? 0;
  const assetPercent = assetLimit > 0 ? Math.min(100, Math.round((assetTotal / assetLimit) * 100)) : 0;
  return (
    <section className="ops-hero">
      <div className="ops-hero-main">
        <Typography.Text className="hero-kicker">SmartOps 本地中心</Typography.Text>
        <Typography.Title level={2}>运维指挥台</Typography.Title>
        <Typography.Paragraph>
          采集、检测、AI 分析、审批、执行、验证一屏掌控，面向客户交付的本地运维闭环。
        </Typography.Paragraph>
        <Space wrap>
          <Button type="primary" onClick={() => ctx.setActiveSection('incidents')}>处理事件</Button>
          <Button onClick={() => ctx.setActiveSection('approvals')}>审批执行</Button>
          <Button onClick={() => ctx.setActiveSection('collection')}>运行采集</Button>
        </Space>
      </div>
      <div className="ops-hero-side">
        <div className="hero-status-row">
          <span>闭环效率</span>
          <strong>{overview?.action_summary.success_rate ?? 0}%</strong>
          <small>执行成功率</small>
        </div>
        <div className="hero-status-row">
          <span>安全边界</span>
          <strong>R1</strong>
          <small>人工审批 / Playbook 执行</small>
        </div>
        <div className={`hero-status-row ${focusCount > 0 ? 'is-attention' : 'is-calm'}`}>
          <span>今日重点</span>
          <strong>{focusCount}</strong>
          <small>高危、待审批、失败执行</small>
        </div>
        <div className="hero-status-row">
          <span>资产额度</span>
          <Progress percent={assetPercent} size="small" showInfo={false} />
          <small>{assetTotal} / {assetLimit || '-'} 台</small>
        </div>
      </div>
    </section>
  );
}

function MetricCard({ title, value, suffix, hint, tone = 'neutral', loading, onClick }: MetricCardProps) {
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

function renderCenterSection(ctx: RenderContext) {
  const { section, payload, loading } = ctx;
  const overview = payload.overview;
  switch (section) {
    case 'assets':
      return renderAssetSection(ctx);
    case 'collection':
      return renderCollection(ctx);
    case 'incidents':
      return renderIncidentSection(ctx);
    case 'approvals':
      return renderApprovalSection(ctx);
    case 'reports':
      return renderReports(ctx);
    case 'im':
      return renderIMChannels(ctx);
    case 'license':
      return renderLicense(ctx);
    case 'ai':
      return renderAIConfig(ctx);
    case 'audit':
      return renderAudit(ctx);
    case 'overview':
    default:
      return (
        <>
          {renderCommandHero(ctx)}
          {renderFirstUseWizard(ctx)}
          <div className="summary-grid center-summary">
            <MetricCard
              title="授权状态"
              value={label(statusText, overview?.license.status)}
              hint={overview?.license.reason ?? '等待授权状态'}
              tone={overview?.license.status === 'active' ? 'success' : 'warning'}
              loading={loading}
              onClick={() => ctx.setActiveSection('license')}
            />
            <MetricCard
              title="资产用量"
              value={overview?.asset_summary.total ?? 0}
              suffix={`/ ${overview?.asset_summary.limit ?? '-'}`}
              hint={`类型：${formatCountMap(overview?.asset_summary.by_type, assetTypeText)}`}
              tone="primary"
              loading={loading}
              onClick={() => ctx.setActiveSection('assets')}
            />
            <MetricCard
              title="采集健康度"
              value={overview?.collection_summary.health_percent ?? 0}
              suffix="%"
              hint={`失败采集：${overview?.collection_summary.failed_runs ?? 0}`}
              tone={(overview?.collection_summary.failed_runs ?? 0) > 0 ? 'warning' : 'success'}
              loading={loading}
              onClick={() => ctx.setActiveSection('collection')}
            />
            <MetricCard
              title="未处理事件"
              value={overview?.incident_summary.open ?? 0}
              hint={`高危：${overview?.incident_summary.by_severity.high ?? 0}`}
              tone={(overview?.incident_summary.open ?? 0) > 0 ? 'danger' : 'neutral'}
              loading={loading}
              onClick={() => ctx.setActiveSection('incidents')}
            />
            <MetricCard
              title="待审批"
              value={overview?.approval_summary.pending ?? 0}
              hint="人工审批保持闭环可控"
              tone={(overview?.approval_summary.pending ?? 0) > 0 ? 'warning' : 'neutral'}
              loading={loading}
              onClick={() => ctx.setActiveSection('approvals')}
            />
            <MetricCard
              title="执行成功率"
              value={overview?.action_summary.success_rate ?? 0}
              suffix="%"
              hint={`失败执行：${overview?.action_summary.failed ?? 0}`}
              tone={(overview?.action_summary.failed ?? 0) > 0 ? 'warning' : 'success'}
              loading={loading}
              onClick={() => ctx.setActiveSection('approvals')}
            />
          </div>
          <section className="workbench">
            <Card title="运维闭环" size="small" loading={loading}>
              <div className="loop-grid">
                {loopLabels.map(([key, text]) => (
                  <button className="loop-step as-button" key={key} onClick={() => ctx.setActiveSection(loopTarget(key))}>
                    <span>{text}</span>
                    <strong>{overview?.loop_summary[key] ?? 0}</strong>
                  </button>
                ))}
              </div>
            </Card>
            <Card title="待处理事项" size="small" loading={loading}>
              <div className="pending-list">
                {ctx.pendingItems.map((item) => (
                  <button className="pending-row as-button" key={item.label} onClick={() => ctx.setActiveSection(item.section)}>
                    <span>{item.label}</span>
                    <Tag color={item.color}>{item.value}</Tag>
                  </button>
                ))}
              </div>
            </Card>
          </section>
          <section className="workbench">
            <Card title="资产与采集" size="small" loading={loading} extra={<Button size="small" onClick={() => ctx.setActiveSection('collection')}>查看采集任务</Button>}>
              <Space direction="vertical" className="full-width" size={14}>
                <Progress percent={overview?.collection_summary.health_percent ?? 0} size="small" />
                <div className="metric-strip">
                  <span>采集运行：{overview?.collection_summary.total_runs ?? 0}</span>
                  <span>失败采集：{overview?.collection_summary.failed_runs ?? 0}</span>
                  <span>资产类型：{formatCountMap(overview?.asset_summary.by_type, assetTypeText)}</span>
                </div>
              </Space>
            </Card>
            {renderRecentItems(ctx)}
          </section>
        </>
      );
  }
}

function renderAssetSection(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  return (
    <>
      <PageActions>
        <Button type="primary" icon={<Plus size={16} />} onClick={() => ctx.setModal('asset')}>新增资产</Button>
        <Button icon={<Plus size={16} />} onClick={() => ctx.setModal('credential')}>新增凭据</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="资产总数" value={payload.assets.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="凭据数量" value={payload.credentials.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="未知健康" value={payload.overview?.asset_summary.by_health.unknown ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="采集失败" value={payload.overview?.collection_summary.failed_runs ?? 0} /></Card>
      </div>
      <section className="workbench">
        <Card title="资产列表" size="small" loading={loading}>
          <Table
            rowKey="asset_id"
            size="small"
            pagination={false}
            dataSource={payload.assets}
            columns={[
              { title: '主机名', dataIndex: 'hostname' },
              { title: 'IP', dataIndex: 'ip' },
              { title: '类型', dataIndex: 'asset_type', render: (value: string) => label(assetTypeText, value) },
              { title: '健康', dataIndex: 'health_status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              { title: '凭据', dataIndex: 'credential_id', render: (value: string) => value || '-' },
              {
                title: '操作',
                render: (_, row: AssetRow) => (
                  <Space size={6} wrap>
                    <Button size="small" onClick={() => ctx.setDetail({ title: `资产详情：${row.hostname}`, content: <JsonView data={row} /> })}>查看详情</Button>
                    <Button size="small" loading={working} onClick={() => ctx.runAction('SSH 测试完成', async () => {
                      const result = await apiJson(`/api/assets/${row.asset_id}/test-ssh`, postBody({}));
                      ctx.setDetail({ title: `SSH 测试：${row.hostname}`, content: <JsonView data={result} /> });
                    })}>测试 SSH</Button>
                    <Button size="small" icon={<ClipboardCopy size={14} />} onClick={() => ctx.copyText(row.asset_id, '资产 ID')}>复制</Button>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
        <Card title="凭据列表" size="small" loading={loading}>
          <Table
            rowKey="credential_id"
            size="small"
            pagination={false}
            dataSource={payload.credentials}
            columns={[
              { title: '名称', dataIndex: 'name' },
              { title: '用户名', dataIndex: 'username' },
              { title: '认证方式', dataIndex: 'auth_type', render: (value: string) => label(authTypeText, value) },
              { title: '操作', render: (_, row: CredentialRow) => <Button size="small" onClick={() => ctx.copyText(row.credential_id, '凭据 ID')}>复制</Button> },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderFirstUseWizard(ctx: RenderContext) {
  const steps = buildFirstUseSteps(ctx);
  const doneCount = steps.filter((step) => step.done).length;
  const percent = Math.round((doneCount / steps.length) * 100);
  const nextStep = steps.find((step) => !step.done);
  return (
    <section className="first-use">
      <Card
        title="首次使用向导"
        size="small"
        loading={ctx.loading}
        extra={<Tag color={percent === 100 ? 'green' : 'blue'}>完成度 {doneCount}/{steps.length}</Tag>}
      >
        <div className="first-use-main">
          <div className="first-use-progress">
            <Progress type="circle" percent={percent} size={88} />
            <Space direction="vertical" size={4}>
              <Typography.Text strong>{nextStep ? `下一步：${nextStep.title}` : '基础闭环已就绪'}</Typography.Text>
              <Typography.Text type="secondary">{nextStep?.description ?? '可以继续处理事件、审批执行和查看周报。'}</Typography.Text>
            </Space>
          </div>
          <div className="first-use-steps">
            {steps.map((step) => (
              <button className={`first-use-step as-button ${step.done ? 'is-done' : ''}`} key={step.key} onClick={step.action}>
                <span>
                  <CheckCircle2 size={16} />
                  <strong>{step.title}</strong>
                  <small>{step.description}</small>
                </span>
                <Tag color={step.done ? 'green' : 'gold'}>{step.done ? '已完成' : step.actionLabel}</Tag>
              </button>
            ))}
          </div>
        </div>
      </Card>
    </section>
  );
}

function buildFirstUseSteps(ctx: RenderContext): FirstUseStep[] {
  const { payload } = ctx;
  const hasCredential = payload.credentials.length > 0;
  const hasAsset = payload.assets.length > 0;
  const hasAssetCredential = payload.assets.some((asset) => Boolean(asset.credential_id));
  const hasCollectionJob = payload.collectionJobs.length > 0;
  const hasCollectionRun = (payload.overview?.collection_summary.total_runs ?? 0) > 0;
  const hasAiAnalysis = (payload.overview?.loop_summary.ai_analyses ?? 0) > 0;
  return [
    {
      key: 'license',
      title: '激活许可证',
      description: '确认本地中心处于有效授权状态。',
      done: payload.overview?.license.status === 'active',
      actionLabel: '去激活',
      action: () => ctx.setModal('license'),
    },
    {
      key: 'credential',
      title: '新增凭据',
      description: '保存 SSH 用户名和密钥引用。',
      done: hasCredential,
      actionLabel: '新增',
      action: () => ctx.setModal('credential'),
    },
    {
      key: 'asset',
      title: '新增资产',
      description: '录入 Linux、Nginx 或 Caddy 资产。',
      done: hasAsset,
      actionLabel: '新增',
      action: () => ctx.setModal('asset'),
    },
    {
      key: 'ssh',
      title: '测试 SSH',
      description: '绑定凭据后在资产列表执行连接测试。',
      done: hasAssetCredential,
      actionLabel: '去测试',
      action: () => ctx.setActiveSection('assets'),
    },
    {
      key: 'collection-job',
      title: '新建采集任务',
      description: '选择资产和采集模板，形成固定采集任务。',
      done: hasCollectionJob,
      actionLabel: '新建',
      action: () => ctx.setModal('collection'),
    },
    {
      key: 'collection-run',
      title: '运行采集',
      description: '运行任务，生成事件和闭环数据。',
      done: hasCollectionRun,
      actionLabel: '去运行',
      action: () => ctx.setActiveSection('collection'),
    },
    {
      key: 'ai',
      title: '配置 AI',
      description: '完成大模型配置后，对事件进行 AI 分析。',
      done: hasAiAnalysis,
      actionLabel: '去配置',
      action: () => ctx.setActiveSection('ai'),
    },
  ];
}

function renderCollection(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  return (
    <>
      <PageActions>
        <Button type="primary" icon={<Plus size={16} />} onClick={() => ctx.setModal('collection')}>新建采集任务</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="采集任务" value={payload.collectionJobs.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="采集运行" value={payload.collectionRuns.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="排队/运行" value={payload.collectionRuns.filter((run) => run.status === 'queued' || run.status === 'running').length} /></Card>
        <Card size="small" loading={loading}><Statistic title="失败采集" value={payload.collectionRuns.filter((run) => run.status === 'failed' || run.status === 'partial_failure').length} /></Card>
        <Card size="small" loading={loading}><Statistic title="采集健康度" value={payload.overview?.collection_summary.health_percent ?? 0} suffix="%" /></Card>
      </div>
      <section className="workbench">
        <Card title="采集任务" size="small" loading={loading}>
          <Table
            rowKey="job_id"
            size="small"
            pagination={false}
            dataSource={payload.collectionJobs}
            columns={[
              { title: '任务', dataIndex: 'name' },
              { title: '模板', dataIndex: 'template_id' },
              { title: '资产数', dataIndex: 'asset_ids', render: (value: string[]) => value.length },
              { title: '调度', dataIndex: 'schedule', render: (value: string) => collectionScheduleLabel(value) },
              { title: '时区', dataIndex: 'timezone', render: (value: string) => value || '-' },
              { title: '下一次运行', dataIndex: 'next_run_at', render: formatTime },
              { title: '最近运行', dataIndex: 'last_run_at', render: formatTime },
              {
                title: '计划状态',
                dataIndex: 'enabled',
                render: (enabled: boolean, row: CollectionJobRow) => (
                  <Tooltip title={enabled ? '停用计划' : '启用计划'}>
                    <Switch
                      size="small"
                      checked={enabled}
                      loading={working}
                      aria-label={enabled ? '停用计划' : '启用计划'}
                      onChange={() => {
                        const endpoint = enabled
                          ? `/api/collection/jobs/${row.job_id}/disable`
                          : `/api/collection/jobs/${row.job_id}/enable`;
                        return ctx.runAction(
                          enabled ? '采集计划已停用' : '采集计划已启用',
                          () => apiJson(endpoint, postBody({})),
                        );
                      }}
                    />
                  </Tooltip>
                ),
              },
              {
                title: '操作',
                render: (_, row: CollectionJobRow) => (
                  <Space size={6}>
                    <Button size="small" icon={<Play size={14} />} loading={working} onClick={() => ctx.runAction('采集任务已运行', async () => {
                      const result = await apiJson(`/api/collection/jobs/${row.job_id}/run`, postBody({}));
                      ctx.setDetail({ title: `运行已入队：${row.name}`, content: <JsonView data={result} /> });
                    })}>立即运行</Button>
                    <Button size="small" onClick={() => ctx.setDetail({ title: `采集任务：${row.name}`, content: <JsonView data={row} /> })}>查看详情</Button>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
        <Card title="采集模板" size="small" loading={loading}>
          <Table
            rowKey="id"
            size="small"
            pagination={false}
            dataSource={payload.collectionTemplates}
            columns={[
              { title: '模板 ID', dataIndex: 'id' },
              { title: '适用资产', dataIndex: 'target_asset_types', render: (value: string[]) => value.map((item) => label(assetTypeText, item)).join('，') },
              { title: '命令数', dataIndex: 'commands', render: (value: unknown[]) => value.length },
              { title: '操作', render: (_, row: CollectionTemplate) => <Button size="small" onClick={() => ctx.setDetail({ title: `模板详情：${row.id}`, content: <JsonView data={row} /> })}>查看详情</Button> },
            ]}
          />
        </Card>
      </section>
      <section className="single-panel">
        <Card title="运行历史" size="small" loading={loading}>
          <Table
            rowKey="run_id"
            size="small"
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            dataSource={payload.collectionRuns}
            columns={[
              { title: '运行 ID', dataIndex: 'run_id' },
              { title: '任务 ID', dataIndex: 'job_id' },
              { title: '触发方式', dataIndex: 'trigger_source', render: (value: string) => value === 'schedule' ? '计划调度' : '手动运行' },
              { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              { title: '资产结果', render: (_, run: CollectionRunRow) => `共 ${run.total_assets}，成功 ${run.success_assets}，失败 ${run.failed_assets}` },
              { title: '开始时间', dataIndex: 'started_at', render: formatTime },
              { title: '结束时间', dataIndex: 'ended_at', render: formatTime },
              {
                title: '操作',
                render: (_, run: CollectionRunRow) => (
                  <Button size="small" onClick={() => ctx.runAction('运行详情已加载', async () => {
                    const runDetail = await apiJson<CollectionRunRow>(`/api/collection/runs/${run.run_id}`);
                    ctx.setDetail({
                      title: `${run.status === 'failed' || run.status === 'partial_failure' ? '失败详情' : '运行详情'}：${run.run_id}`,
                      content: <CollectionRunDetail run={runDetail} />,
                    });
                  }, false)}>{run.status === 'failed' || run.status === 'partial_failure' ? '失败详情' : '查看详情'}</Button>
                ),
              },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function CollectionRunDetail({ run }: { run: CollectionRunRow }) {
  return (
    <Descriptions column={1} bordered size="small">
      <Descriptions.Item label="运行 ID">{run.run_id}</Descriptions.Item>
      <Descriptions.Item label="任务 ID">{run.job_id}</Descriptions.Item>
      <Descriptions.Item label="状态"><Tag color={statusColor(run.status)}>{label(statusText, run.status)}</Tag></Descriptions.Item>
      <Descriptions.Item label="触发方式">{run.trigger_source === 'schedule' ? '计划调度' : '手动运行'}</Descriptions.Item>
      <Descriptions.Item label="资产结果">共 {run.total_assets}，成功 {run.success_assets}，失败 {run.failed_assets}</Descriptions.Item>
      <Descriptions.Item label="开始时间">{formatTime(run.started_at)}</Descriptions.Item>
      <Descriptions.Item label="结束时间">{formatTime(run.ended_at)}</Descriptions.Item>
      <Descriptions.Item label="运行说明">{collectionRunUserMessage(run)}</Descriptions.Item>
    </Descriptions>
  );
}

function collectionRunUserMessage(run: CollectionRunRow): string {
  switch (run.status) {
    case 'queued':
      return '任务已进入队列，正在等待执行。';
    case 'running':
      return '任务正在执行，请稍候查看结果。';
    case 'success':
      return '全部资产采集成功。';
    case 'partial_failure':
      return '部分资产采集未完成，请检查资产连通性与凭据配置。';
    case 'failed':
      return '采集未完成，请检查资产连通性、凭据和任务配置后重试。';
    case 'cancelled':
      return '任务已取消，未继续执行。';
    default:
      return '运行状态已更新，请刷新后查看。';
  }
}

function renderIncidentSection(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  return (
    <>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="事件总数" value={payload.incidents.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="未处理事件" value={payload.overview?.incident_summary.open ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="高危事件" value={payload.overview?.incident_summary.by_severity.high ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="AI 分析" value={payload.overview?.loop_summary.ai_analyses ?? 0} /></Card>
      </div>
      <section className="single-panel">
        <Card title="事件列表" size="small" loading={loading}>
          <Table
            rowKey="incident_id"
            size="small"
            pagination={false}
            dataSource={payload.incidents}
            columns={[
              { title: '标题', dataIndex: 'title' },
              { title: '级别', dataIndex: 'severity', render: (value: string) => <Tag color={severityColor(value)}>{label(severityText, value)}</Tag> },
              { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              { title: '关联资产', dataIndex: 'asset_ids', render: (value: string[]) => value?.join(', ') || '-' },
              {
                title: '操作',
                render: (_, row: IncidentRow) => (
                  <Space size={6} wrap>
                    <Button size="small" onClick={() => ctx.setDetail({ title: `事件详情：${row.title}`, content: <JsonView data={row} /> })}>查看详情</Button>
                    <Button size="small" loading={working} onClick={() => ctx.runAction('AI 分析完成', async () => {
                      const result = await apiJson(`/api/incidents/${row.incident_id}/analyze`, postBody({ data_policy: 'controlled_raw' }));
                      ctx.setDetail({ title: `AI 分析：${row.title}`, content: <JsonView data={result} /> });
                    })}>AI 分析</Button>
                    <Button size="small" type="primary" onClick={() => ctx.openApprovalModal(row)}>发起审批</Button>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderApprovalSection(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  return (
    <>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="审批总数" value={payload.approvals.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="待审批" value={payload.overview?.approval_summary.pending ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="执行记录" value={payload.actionRuns.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="执行成功率" value={payload.overview?.action_summary.success_rate ?? 0} suffix="%" /></Card>
      </div>
      <section className="workbench">
        <Card title="审批请求" size="small" loading={loading}>
          <Table
            rowKey="approval_request_id"
            size="small"
            pagination={false}
            dataSource={payload.approvals}
            columns={[
              { title: '审批 ID', dataIndex: 'approval_request_id' },
              { title: 'Playbook', dataIndex: 'playbook_id' },
              { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              {
                title: '操作',
                render: (_, row: ApprovalRow) => (
                  <Space size={6} wrap>
                    <Button size="small" onClick={() => ctx.setDetail({ title: `审批详情：${row.approval_request_id}`, content: <JsonView data={row} /> })}>查看详情</Button>
                    <Button size="small" type="primary" disabled={row.status !== 'pending'} loading={working} onClick={() => ctx.runAction('审批已批准', () => apiJson(`/api/approvals/${row.approval_request_id}/approve`, postBody({})))}>批准</Button>
                    <Button size="small" danger disabled={row.status !== 'pending'} loading={working} onClick={() => ctx.runAction('审批已拒绝', () => apiJson(`/api/approvals/${row.approval_request_id}/reject`, postBody({})))}>拒绝</Button>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
        <Card title="执行记录" size="small" loading={loading}>
          <Table
            rowKey="action_run_id"
            size="small"
            pagination={false}
            dataSource={payload.actionRuns}
            columns={[
              { title: '执行 ID', dataIndex: 'action_run_id' },
              { title: '审批 ID', dataIndex: 'approval_request_id' },
              { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
              { title: '验证', dataIndex: 'verification_result', render: (value: ActionRunRow['verification_result']) => value?.summary || '-' },
              { title: '操作', render: (_, row: ActionRunRow) => <Button size="small" onClick={() => ctx.setDetail({ title: `执行详情：${row.action_run_id}`, content: renderActionRunDetail(row) })}>查看详情</Button> },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderIMChannels(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  const commandExamples = [
    '查看异常',
    '分析 inc_xxx',
    '给出修改建议 inc_xxx',
    '执行 nginx_config_test inc_xxx',
    '批准 apr_xxx',
    '拒绝 apr_xxx',
  ];
  return (
    <>
      <div className="page-actions">
        <Space wrap>
          <Alert
            type="info"
            showIcon
            message="当前已支持飞书、钉钉和企业微信群机器人通知、测试消息与审批链接；群内双向对话将在平台事件回调接入后开放。"
          />
          <Button type="primary" icon={<Plus size={16} />} onClick={() => ctx.setModal('im')}>新增通知通道</Button>
        </Space>
      </div>
      <section className="im-guide-grid">
        <Card title="接入能力" size="small" loading={loading}>
          <Space direction="vertical" size={10} className="full-width">
            <Typography.Text>本地中心{' -> '}飞书/钉钉/企业微信群机器人</Typography.Text>
            <Typography.Text type="secondary">标准化指令接口 <Typography.Text code>/api/im/commands</Typography.Text> 仅供受控 Adapter 测试，暂不作为公网回调入口。</Typography.Text>
            <Alert
              type="warning"
              showIcon
              message="执行类指令先创建审批，不直接执行。批准后仍按 R1 Playbook、人工审批、验证和审计链路处理。"
            />
          </Space>
        </Card>
        <Card title="常用指令" size="small" loading={loading}>
          <div className="command-list">
            {commandExamples.map((item) => <Tag key={item}>{item}</Tag>)}
          </div>
        </Card>
      </section>
      <section className="single-panel">
        <Card title="IM 交互通道" size="small" loading={loading}>
          <Table
            rowKey="channel_id"
            size="small"
            pagination={false}
            dataSource={payload.imChannels}
            columns={[
              { title: '通道 ID', dataIndex: 'channel_id' },
              { title: '接入方式', dataIndex: 'channel_type', render: (value: string) => channelTypeText[value] ?? value },
              { title: '签名密钥', dataIndex: 'has_signing_secret', render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '已配置' : '未配置'}</Tag> },
              { title: '状态', dataIndex: 'enabled', render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '已启用' : '已停用'}</Tag> },
              {
                title: '操作',
                render: (_, row: IMChannelRow) => (
                  <Button
                    size="small"
                    loading={working}
                    onClick={() => ctx.runAction('测试消息已发送', () => apiJson(`/api/im/channels/${row.channel_id}/test`, postBody({})))}
                  >
                    发送测试
                  </Button>
                ),
              },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderActionRunDetail(row: ActionRunRow) {
  const checks = row.verification_result?.checks ?? [];
  const failedCheck = checks.find((check) => check.status !== 'success');
  const failureReason = row.status === 'success'
    ? '无'
    : (failedCheck?.message || row.stderr || '执行失败，请检查错误输出和验证检查。');
  return (
    <Space direction="vertical" size={14} className="full-width">
      <Card title="基础信息" size="small">
        <Descriptions bordered size="small" column={1}>
          <Descriptions.Item label="执行 ID">{row.action_run_id}</Descriptions.Item>
          <Descriptions.Item label="审批 ID">{row.approval_request_id}</Descriptions.Item>
          <Descriptions.Item label="状态"><Tag color={statusColor(row.status)}>{label(statusText, row.status)}</Tag></Descriptions.Item>
          <Descriptions.Item label="退出码">{row.exit_code ?? '-'}</Descriptions.Item>
          <Descriptions.Item label="验证结果">
            {row.verification_result ? <Tag color={statusColor(row.verification_result.status)}>{row.verification_result.summary}</Tag> : '暂无'}
          </Descriptions.Item>
        </Descriptions>
      </Card>
      <Alert
        type={row.status === 'success' ? 'success' : 'error'}
        showIcon
        message={row.status === 'success' ? '执行成功' : '失败原因'}
        description={failureReason}
      />
      <Card title="验证检查" size="small">
        <Table
          className="verification-check-list"
          rowKey="name"
          size="small"
          pagination={false}
          dataSource={checks}
          columns={[
            { title: '检查项', dataIndex: 'name' },
            { title: '检查结果', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
            { title: '说明', dataIndex: 'message' },
          ]}
        />
      </Card>
      <section className="action-output">
        <Card title="标准输出" size="small"><pre className="code-block">{row.stdout || '无'}</pre></Card>
        <Card title="错误输出" size="small"><pre className="code-block">{row.stderr || '无'}</pre></Card>
      </section>
      <details>
        <summary>查看原始数据</summary>
        <JsonView data={row} />
      </details>
    </Space>
  );
}

function renderReports(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  return (
    <>
      <PageActions>
        <Button type="primary" loading={working} onClick={() => ctx.runAction('周报已生成', () => apiJson('/api/reports/weekly/run', postBody({})))}>生成周报</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="历史周报" value={payload.weeklyReports.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="采集运行" value={payload.overview?.collection_summary.total_runs ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="事件总数" value={payload.overview?.incident_summary.total ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="执行总数" value={payload.overview?.action_summary.total ?? 0} /></Card>
      </div>
      <section className="single-panel">
        <Card title="周报列表" size="small" loading={loading}>
          <Table
            rowKey="report_id"
            size="small"
            pagination={false}
            dataSource={payload.weeklyReports}
            columns={[
              { title: '报告 ID', dataIndex: 'report_id' },
              { title: '周期开始', dataIndex: 'week_start', render: formatTime },
              { title: '健康分', dataIndex: 'health_score' },
              {
                title: '操作',
                render: (_, row: WeeklyReportRow) => (
                  <Space size={6}>
                    <Button size="small" onClick={() => ctx.setDetail({ title: `周报：${row.report_id}`, content: <Typography.Paragraph><pre className="code-block">{row.content_markdown}</pre></Typography.Paragraph> })}>查看</Button>
                    <Button size="small" onClick={() => ctx.copyText(row.content_markdown, '周报内容')}>复制</Button>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </section>
    </>
  );
}

function renderLicense(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  const license = payload.overview?.license;
  return (
    <>
      <PageActions>
        <Button type="primary" onClick={() => ctx.setModal('license')}>激活许可证</Button>
        <Button loading={working} onClick={() => ctx.runAction('心跳已发送', () => apiJson('/api/license/heartbeat', postBody({})))}>手动心跳</Button>
        <Button onClick={() => ctx.copyText(JSON.stringify(license ?? {}, null, 2), '授权信息')}>复制授权信息</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="授权状态" value={label(statusText, license?.status)} /></Card>
        <Card size="small" loading={loading}><Statistic title="资产额度" value={payload.overview?.asset_summary.limit ?? license?.max_assets ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="已用资产" value={payload.assets.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="心跳时间" value={formatTime(license?.last_heartbeat_at)} /></Card>
      </div>
      <section className="single-panel">
        <Card title="授权能力" size="small" loading={loading}>
          <Descriptions size="small" column={1}>
            <Descriptions.Item label="状态">{label(statusText, license?.status)}</Descriptions.Item>
            <Descriptions.Item label="原因">{license?.reason ?? '-'}</Descriptions.Item>
            <Descriptions.Item label="功能">{tagList(license?.enabled_features ?? [], featureText)}</Descriptions.Item>
            <Descriptions.Item label="模式">{tagList(license?.allowed_modes ?? [], featureText)}</Descriptions.Item>
          </Descriptions>
        </Card>
      </section>
    </>
  );
}

function renderAIConfig(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  const config = payload.aiConfig;
  return (
    <>
      <PageActions>
        <Button
          type="primary"
          loading={working}
          onClick={() => ctx.runAction('AI 配置检查完成', async () => {
            const result = await apiJson<AIConfigStatus>('/api/ai/test', postBody({}));
            ctx.setDetail({ title: 'AI 配置检查', content: <JsonView data={result} /> });
            return result;
          }, false)}
        >
          测试连接
        </Button>
        <Button onClick={() => ctx.setActiveSection('incidents')}>去事件分析</Button>
      </PageActions>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="配置状态" value={config?.configured ? '已启用' : '待开通'} /></Card>
        <Card size="small" loading={loading}><Statistic title="服务模式" value="托管 AI" /></Card>
        <Card size="small" loading={loading}><Statistic title="凭据策略" value={config?.customer_visible_secret ? '需检查' : '云端托管'} /></Card>
        <Card size="small" loading={loading}><Statistic title="模型服务" value={config?.model_alias ?? '托管模型'} /></Card>
      </div>
      <section className="workbench">
        <Card title="AI 配置" size="small" loading={loading}>
          <Alert
            type={config?.configured ? 'success' : 'warning'}
            showIcon
            message={config?.message ?? '正在读取 AI 配置状态'}
          />
          <Descriptions className="section-descriptions" bordered size="small" column={1}>
            <Descriptions.Item label="服务提供方">{config?.provider_label ?? 'SmartOps 托管 AI'}</Descriptions.Item>
            <Descriptions.Item label="服务模式">由 SmartOps 云授权后台统一托管和审计</Descriptions.Item>
            <Descriptions.Item label="模型服务">{config?.model_alias ?? '托管模型'}</Descriptions.Item>
            <Descriptions.Item label="凭据可见性">{config?.customer_visible_secret ? '需检查' : '不在浏览器展示'}</Descriptions.Item>
          </Descriptions>
        </Card>
        <Card title="凭据由 SmartOps 云授权后台托管" size="small" loading={loading}>
          <Space direction="vertical" className="full-width" size={12}>
            <Typography.Text>供应商凭据由 SmartOps 云授权后台或托管 AI 网关保存，客户浏览器和本地中心页面不会展示。</Typography.Text>
            <Typography.Text type="secondary">中心端只通过授权通道发起事件分析请求，并接受云端额度、频率和审计控制。</Typography.Text>
            <Typography.Text type="secondary">需要启用或调整模型服务时，请在云授权后台为对应客户/安装实例开通托管 AI 能力。</Typography.Text>
          </Space>
        </Card>
      </section>
    </>
  );
}

function renderAudit(ctx: RenderContext) {
  const { payload, loading } = ctx;
  return (
    <>
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="审计事件" value={payload.overview?.loop_summary.audit_events ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="已验证" value={payload.overview?.loop_summary.verified_actions ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="已执行" value={payload.overview?.loop_summary.executed_actions ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="最近记录" value={payload.overview?.recent_items.length ?? 0} /></Card>
      </div>
      <section className="single-panel">{renderRecentItems(ctx)}</section>
    </>
  );
}

function renderRecentItems(ctx: RenderContext) {
  const items = ctx.payload.overview?.recent_items ?? [];
  return (
    <Card title="最近闭环记录" size="small" loading={ctx.loading}>
      <Table
        rowKey="id"
        size="small"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '类型', dataIndex: 'type', render: (value: string) => value === 'incident' ? '事件' : value },
          { title: '标题', dataIndex: 'title' },
          { title: '级别', dataIndex: 'severity', render: (value: string) => <Tag color={severityColor(value)}>{label(severityText, value)}</Tag> },
          { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> },
          {
            title: 'AI 摘要',
            dataIndex: 'ai_summary',
            render: (value: string | null) => value ? <Typography.Text ellipsis={{ tooltip: value }} className="table-summary">{value}</Typography.Text> : '-',
          },
          { title: '审批', dataIndex: 'approval_status', render: (value: string | null) => value ? <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> : '-' },
          { title: 'Playbook', dataIndex: 'playbook_id', render: (value: string | null) => value || '-' },
          { title: '执行', dataIndex: 'action_status', render: (value: string | null) => value ? <Tag color={statusColor(value)}>{label(statusText, value)}</Tag> : '-' },
          { title: '验证', dataIndex: 'verification_status', render: (value: string | null, row: RecentItem) => value ? <Tag color={statusColor(value)}>{row.verification_summary || label(statusText, value)}</Tag> : '-' },
          { title: '操作', render: (_, row: RecentItem) => <Button size="small" onClick={() => ctx.setDetail({ title: row.title, content: <JsonView data={row} /> })}>查看详情</Button> },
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
    throw new Error(toCustomerError(detail));
  }
  return (await response.json()) as T;
}

function postBody(body: unknown): RequestInit {
  return { method: "POST", headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function buildPendingItems(data: OverviewData | null): PendingItem[] {
  return [
    { label: '高危事件', value: data?.incident_summary.by_severity.high ?? 0, color: 'red', section: 'incidents' },
    { label: '等待审批', value: data?.approval_summary.pending ?? 0, color: 'gold', section: 'approvals' },
    { label: '采集失败', value: data?.collection_summary.failed_runs ?? 0, color: 'orange', section: 'collection' },
    { label: '执行失败', value: data?.action_summary.failed ?? 0, color: 'volcano', section: 'approvals' },
  ];
}

function loopTarget(key: keyof OverviewData['loop_summary']): CenterSection {
  if (key === 'collection_runs') return 'collection';
  if (key === 'detected_incidents' || key === 'ai_analyses') return 'incidents';
  if (key === 'pending_approvals' || key === 'executed_actions' || key === 'verified_actions') return 'approvals';
  return 'audit';
}

function defaultPlaybookForIncident(incident: IncidentRow) {
  if (incident.title.toLowerCase().includes('caddy')) return 'caddy_reload';
  return 'nginx_reload';
}

function playbookName(playbook: PlaybookOptionRow) {
  return playbookText[playbook.playbook_id] ?? playbook.name;
}

function playbookAuditCategory(playbook: PlaybookOptionRow) {
  return auditCategoryText[playbook.audit_category] ?? playbook.audit_category;
}

function renderPlaybookSafetyNote(playbook?: PlaybookOptionRow) {
  if (!playbook) return null;
  return (
    <Alert
      className="playbook-safety-note"
      type={playbook.is_read_only ? 'info' : 'warning'}
      showIcon
      message={`${playbookName(playbook)}：${playbook.safety_summary}`}
      description={
        <Space wrap size={6}>
          <Tag color="blue">风险等级：{playbook.risk_label}</Tag>
          <Tag color={playbook.requires_approval ? 'gold' : 'green'}>{playbook.requires_approval ? '需要审批' : '无需审批'}</Tag>
          <Tag color={playbook.is_read_only ? 'cyan' : 'volcano'}>{playbook.is_read_only ? '只读验证' : '会执行变更'}</Tag>
          <Tag color="blue">审计分类：{playbookAuditCategory(playbook)}</Tag>
        </Space>
      }
    />
  );
}

function splitTags(value?: string) {
  if (!value) return [];
  return String(value).split(/[,，]/).map((item) => item.trim()).filter(Boolean);
}

function resolveCollectionSchedule(values: CollectionScheduleFormValues) {
  if (values.scheduleMode === 'manual') return 'manual';
  if (values.scheduleMode === 'preset') return values.schedulePreset || '0 * * * *';
  return values.customCron?.trim() || 'manual';
}

function validateCronExpression(_: unknown, value?: string) {
  const fields = value?.trim().split(/\s+/) ?? [];
  const cronField = /^[\dA-Za-z*\/?,#-]+$/;
  if (fields.length !== 5 || fields.some((field) => !cronField.test(field))) {
    return Promise.reject(new Error('五段 Cron 表达式格式无效'));
  }
  return Promise.resolve();
}

function collectionScheduleLabel(value: string) {
  if (value === 'manual') return '手动运行';
  return collectionSchedulePresets.find((preset) => preset.value === value)?.label ?? value;
}

function assetOptions() {
  return Object.entries(assetTypeText).map(([value, labelText]) => ({ value, label: labelText }));
}

function buildChannelOptions(channels: IMChannelRow[]) {
  return [
    { value: 'console', label: '控制台审批' },
    ...channels
      .filter((channel) => channel.enabled)
      .map((channel) => ({
        value: channel.channel_id,
        label: `${channelTypeText[channel.channel_type]} · ${channel.channel_id}`,
      })),
  ];
}

function countRows(value?: CountMap) {
  return Object.entries(value ?? {}).map(([name, count]) => ({ name, count }));
}

function formatCountMap(value?: CountMap, map?: Record<string, string>) {
  if (!value || Object.keys(value).length === 0) return '暂无';
  return Object.entries(value).map(([key, count]) => `${map ? label(map, key) : key} ${count}`).join('，');
}

function label(map: Record<string, string>, value?: string | null) {
  if (!value) return '未知';
  return map[value] ?? value;
}

function formatTime(value?: string | null) {
  if (!value) return '-';
  return new Date(value).toLocaleString('zh-CN', { hour12: false });
}

function tagList(values: string[], map: Record<string, string>) {
  if (values.length === 0) return '-';
  return <Space wrap>{values.map((item) => <Tag key={item}>{label(map, item)}</Tag>)}</Space>;
}

function severityColor(value?: string) {
  if (value === 'critical' || value === 'high') return 'red';
  if (value === 'medium') return 'orange';
  return 'blue';
}

function statusColor(value?: string) {
  if (value === 'success' || value === 'active' || value === 'approved' || value === 'healthy') return 'green';
  if (value === 'pending' || value === 'warning' || value === 'queued' || value === 'running' || value === 'partial_failure') return 'gold';
  if (value === 'failed' || value === 'rejected' || value === 'cancelled') return 'red';
  return 'default';
}

function errorMessage(err: unknown) {
  return err instanceof Error ? err.message : '操作失败';
}

function AuthLoading({ label: labelText }: { label: string }) {
  return <div className="auth-shell"><div className="auth-loading"><span className="brand-mark">S</span><Typography.Text>{labelText}</Typography.Text></div></div>;
}

function CenterLogin({ form, loading, error, onFinish }: { form: FormInstance<LoginValues>; loading: boolean; error: string | null; onFinish: (values: LoginValues) => void }) {
  return (
    <ConfigProvider locale={zhCN} theme={{ token: { borderRadius: 6, colorPrimary: '#0f766e', fontFamily: 'Inter, PingFang SC, Microsoft YaHei, system-ui, sans-serif' } }}>
      <main className="auth-shell">
        <section className="auth-panel" aria-label="SmartOps 本地中心登录">
          <div className="auth-brand"><span className="brand-mark">S</span><div><strong>SmartOps 本地中心</strong><small>客户运维管理平台</small></div></div>
          <div className="auth-heading"><Typography.Title level={3}>登录本地中心</Typography.Title><Typography.Text type="secondary">使用管理员或只读审计员账号继续</Typography.Text></div>
          {error ? <Alert type="error" showIcon message={error} /> : null}
          <Form form={form} layout="vertical" requiredMark={false} onFinish={onFinish}>
            <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}><Input autoComplete="username" placeholder="请输入用户名" /></Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}><Input.Password autoComplete="current-password" placeholder="请输入密码" /></Form.Item>
            <Button type="primary" htmlType="submit" loading={loading} block>登录</Button>
          </Form>
          <Typography.Text className="auth-footnote">账号由部署管理员在本机运行环境中配置</Typography.Text>
        </section>
      </main>
    </ConfigProvider>
  );
}

function toCustomerError(detail: string) {
  if (detail.includes('AI provider is not configured')) return '托管 AI 服务未启用：请联系 SmartOps 云授权后台开通后再进行事件分析。';
  if (detail.includes('asset has no SSH credential')) return '资产未绑定 SSH 凭据：请先在“资产凭据”中绑定可用凭据，再执行测试、采集或 Playbook。';
  if (detail.includes('SSH credential not found')) return 'SSH 凭据不存在：请检查资产绑定的凭据是否已删除或不可用。';
  if (detail.includes('SSH command failed')) return `SSH 执行失败：${detail.replace('SSH command failed:', '').trim() || '请检查主机网络、端口和凭据。'}`;
  if (detail.includes('license does not allow')) return '当前许可证不允许执行该操作：请检查授权状态、功能开关和资产额度。';
  if (detail.includes('asset limit exceeded')) return '资产数量已达到许可证额度：请清理无效资产或联系服务商扩容。';
  if (detail.includes('license missing')) return '许可证未激活：请先完成授权激活。';
  if (detail.includes('approval request not found')) return '审批单不存在或已被处理，请刷新页面后重试。';
  return detail;
}

ReactDOM.createRoot(document.getElementById('root')!).render(<App />);
