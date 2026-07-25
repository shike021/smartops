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
  CheckCircle2,
  ClipboardCopy,
  Database,
  FileClock,
  KeyRound,
  ListChecks,
  Mail,
  Plus,
  RefreshCcw,
  Server,
  Settings2,
  LogOut,
  ShieldCheck,
  UsersRound,
} from 'lucide-react';
import { AssetManagement } from './assets/AssetManagement';
import type { AssetRow, CredentialRow } from './assets/AssetManagement';
import { CredentialManagement } from './credentials/CredentialManagement';
import { OperationHistory } from './operations/OperationHistory';
import { NotificationSettings } from './notifications/NotificationSettings';
import { SystemSettings } from './settings/SystemSettings';
import type { AIConfigStatus } from './settings/SystemSettings';
import { InspectionManagement } from './inspections/InspectionManagement';
import type { CollectionJobRow, CollectionRunRow, CollectionTemplate } from './inspections/InspectionManagement';
import { ApprovalCenter, EventCenter } from './events/EventApprovalManagement';
import type { ActionRunRow, ApprovalRow, IncidentRow } from './events/EventApprovalManagement';
import { UserManagement } from './users/UserManagement';
import { MessageIntegration } from './im/MessageIntegration';
import { formatChinaTime } from './time';
import './styles.css';

type CountMap = Record<string, number>;
type CenterSection = 'overview' | 'assets' | 'credentials' | 'collection' | 'incidents' | 'approvals' | 'audit' | 'reports' | 'im' | 'notifications' | 'license' | 'users' | 'settings';
type ModalKey = 'asset' | 'collection' | 'approval' | 'im' | 'directIm' | 'directBinding' | 'license' | null;
type AuthUser = { username: string; role: 'system_admin' | 'operations_user'; role_label: string };
type LoginValues = { username: string; password: string };

const INITIAL_LOAD_RETRY_DELAYS_MS = [400, 1200];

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

type CollectionScheduleFormValues = {
  name: string;
  asset_ids: string[];
  template_id: string;
  scheduleMode: 'manual' | 'preset' | 'custom';
  schedulePreset?: string;
  customCron?: string;
  timezone: string;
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

type WeeklyReportRow = {
  report_id: string;
  week_start: string;
  health_score: number;
  content_markdown: string;
  stats?: {
    problems_found?: number;
    problems_handled?: number;
    manual_operations_count?: number;
  };
};

type IMChannelRow = {
  channel_id: string;
  channel_type: 'feishu' | 'dingtalk' | 'wecom';
  enabled: boolean;
  has_signing_secret: boolean;
};

type DirectIMConnectionRow = { connection_id: string; platform: 'qq' | 'wechat'; name: string; enabled: boolean; status: string; has_credentials: boolean; last_error?: string | null };
type DirectIMBindingRow = { binding_id: string; connection_id: string; user_id: number; username?: string | null; role?: string | null; external_user_id?: string | null; status: string; last_seen_at?: string | null };
type UserRow = { id: number; username: string; role: 'system_admin' | 'operations_user'; is_active: boolean };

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
  directIMConnections: DirectIMConnectionRow[];
  directIMBindings: DirectIMBindingRow[];
  users: UserRow[];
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
  directIMConnections: [],
  directIMBindings: [],
  users: [],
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
  private_key: 'SSH 私钥',
  token: 'Token',
  api_key: 'API Key',
  database: '数据库账号',
  cloud_access_key: '云访问密钥',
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
  assets: '资产管理',
  credentials: '账号凭据',
  collection: '巡检任务',
  incidents: '事件中心',
  approvals: '工单审批',
  audit: '操作历史',
  reports: '报告中心',
  im: '消息接入',
  notifications: '通知设置',
  license: '许可证',
  users: '用户管理',
  settings: '系统设置',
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
  const [collectionForm] = Form.useForm();
  const scheduleMode = Form.useWatch('scheduleMode', collectionForm) ?? 'manual';
  const [approvalForm] = Form.useForm();
  const [imForm] = Form.useForm();
  const [directImForm] = Form.useForm();
  const [directBindingForm] = Form.useForm();
  const [licenseForm] = Form.useForm();
  const [loginForm] = Form.useForm<LoginValues>();

  async function refreshData() {
    setLoading(true);
    const failures: string[] = [];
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
      directIMConnections,
      directIMBindings,
      users,
      aiConfig,
    ] = await Promise.all([
      loadInitialData<OverviewData | null>('总览数据', '/api/dashboard', () => apiJson<OverviewData>('/api/dashboard'), null, failures),
      loadInitialData('资产列表', '/api/assets', () => fetchItems<AssetRow>('/api/assets'), [], failures),
      loadInitialData('账号凭据', '/api/credentials', () => fetchItems<CredentialRow>('/api/credentials'), [], failures),
      loadInitialData('巡检任务', '/api/collection/jobs', () => fetchItems<CollectionJobRow>('/api/collection/jobs'), [], failures),
      loadInitialData('巡检记录', '/api/collection/runs', () => fetchItems<CollectionRunRow>('/api/collection/runs'), [], failures),
      loadInitialData('巡检模板', '/api/collection/templates', () => fetchItems<CollectionTemplate>('/api/collection/templates'), [], failures),
      loadInitialData('执行剧本', '/api/playbooks', () => fetchItems<PlaybookOptionRow>('/api/playbooks'), [], failures),
      loadInitialData('事件中心', '/api/incidents', () => fetchItems<IncidentRow>('/api/incidents'), [], failures),
      loadInitialData('工单审批', '/api/approvals', () => fetchItems<ApprovalRow>('/api/approvals'), [], failures),
      loadInitialData('执行记录', '/api/action-runs', () => fetchItems<ActionRunRow>('/api/action-runs'), [], failures),
      loadInitialData('周报', '/api/reports/weekly', () => fetchItems<WeeklyReportRow>('/api/reports/weekly'), [], failures),
      loadInitialData('消息接入', '/api/im/channels', () => fetchItems<IMChannelRow>('/api/im/channels'), [], failures),
      currentUser?.role === 'system_admin'
        ? loadInitialData('单聊连接', '/api/im/direct-connections', () => fetchItems<DirectIMConnectionRow>('/api/im/direct-connections'), [], failures)
        : Promise.resolve([] as DirectIMConnectionRow[]),
      currentUser?.role === 'system_admin'
        ? loadInitialData('单聊绑定', '/api/im/direct-bindings', () => fetchItems<DirectIMBindingRow>('/api/im/direct-bindings'), [], failures)
        : Promise.resolve([] as DirectIMBindingRow[]),
      currentUser?.role === 'system_admin'
        ? loadInitialData('用户管理', '/api/users', () => fetchItems<UserRow>('/api/users'), [], failures)
        : Promise.resolve([] as UserRow[]),
      loadInitialData<AIConfigStatus | null>('AI 服务状态', '/api/ai/config', () => apiJson<AIConfigStatus>('/api/ai/config'), null, failures),
    ]);
    setPayload({ overview, assets, credentials, collectionJobs, collectionRuns, collectionTemplates, playbooks, incidents, approvals, actionRuns, weeklyReports, imChannels, directIMConnections, directIMBindings, users, aiConfig });
    setError(failures.length ? `以下模块暂未加载：${failures.join('；')}` : null);
    setLoading(false);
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
  const approvalPlaybooks = selectedIncident?.latest_analysis?.approval_required
    ? payload.playbooks.filter((item) => selectedIncident.latest_analysis?.recommended_playbooks.some((recommendation) => recommendation.playbook_id === item.playbook_id))
    : [];

  async function runAction(successMessage: string, action: () => Promise<unknown>, refresh = true) {
    setWorking(true);
    try {
      const result = await action();
      setNotice(successMessage);
      if (refresh) {
        // The write has succeeded. Let the dialog close immediately and refresh the page in the background.
        void refreshData().catch((refreshError) => setError(errorMessage(refreshError)));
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
      playbook_id: incident.latest_analysis?.recommended_playbooks.find((item) => item.playbook_id)?.playbook_id,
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
              { key: 'assets', icon: <Server size={17} />, label: '资产管理' },
              { key: 'credentials', icon: <KeyRound size={17} />, label: '账号凭据' },
              { key: 'collection', icon: <Database size={17} />, label: '巡检任务' },
              { key: 'incidents', icon: <Bell size={17} />, label: '事件中心' },
              { key: 'approvals', icon: <CheckCircle2 size={17} />, label: '工单审批' },
              { key: 'audit', icon: <FileClock size={17} />, label: '操作历史' },
              { key: 'reports', icon: <ListChecks size={17} />, label: '报告中心' },
              ...(currentUser.role === 'system_admin' ? [{ key: 'im', icon: <Bell size={17} />, label: '消息接入' }] : []),
              ...(currentUser.role === 'system_admin' ? [{ key: 'notifications', icon: <Mail size={17} />, label: '通知设置' }] : []),
              { key: 'license', icon: <KeyRound size={17} />, label: '许可证' },
              ...(currentUser.role === 'system_admin' ? [{ key: 'users', icon: <UsersRound size={17} />, label: '用户管理' }] : []),
              ...(currentUser.role === 'system_admin' ? [{ key: 'settings', icon: <Settings2 size={17} />, label: '系统设置' }] : []),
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
            {currentUser.role === 'operations_user' ? <Alert className="top-alert" type="info" showIcon message="当前为运维人员" description="可以管理日常资产、运行巡检、分析事件并发起审批；系统管理和审批决定由系统管理员处理。" /> : null}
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
              role: currentUser.role,
              roleLabel: currentUser.role_label,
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

      <Modal title="新建巡检任务" open={modal === 'collection'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => collectionForm.submit()} okText="保存" cancelText="取消">
        <Form form={collectionForm} layout="vertical" onFinish={async (values) => {
          const schedule = resolveCollectionSchedule(values);
          const result = await runAction('巡检任务已创建', () => apiJson('/api/collection/jobs', postBody({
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

      <Modal title="新增单聊连接" open={modal === 'directIm'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => directImForm.submit()} okText="保存" cancelText="取消">
        <Form form={directImForm} layout="vertical" initialValues={{ platform: 'qq', enabled: true }} onFinish={async (values) => {
          const config = values.platform === 'qq' ? { app_id: values.app_id, app_secret: values.app_secret } : {};
          const result = await runAction('单聊连接已创建', () => apiJson('/api/im/direct-connections', postBody({ platform: values.platform, name: values.name, config, enabled: values.enabled })));
          if (!result) return;
          directImForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="platform" label="平台" rules={[{ required: true }]}><Select options={[{ value: 'qq', label: 'QQ 官方机器人' }, { value: 'wechat', label: '微信 iLink（Beta）' }]} /></Form.Item>
          <Form.Item name="name" label="连接名称" rules={[{ required: true, message: '请输入连接名称' }]}><Input placeholder="例如：生产环境值班 QQ" /></Form.Item>
          <Form.Item noStyle shouldUpdate={(previous, current) => previous.platform !== current.platform}>
            {({ getFieldValue }) => getFieldValue('platform') === 'qq' ? <>
              <Form.Item name="app_id" label="QQ AppID" rules={[{ required: true }]}><Input.Password /></Form.Item>
              <Form.Item name="app_secret" label="QQ AppSecret" rules={[{ required: true }]}><Input.Password /></Form.Item>
            </> : <Alert showIcon type="info" message="创建后点击“开始扫码”，使用微信扫描二维码完成 iLink 连接。" />}
          </Form.Item>
          <Form.Item name="enabled" valuePropName="checked"><Checkbox>启用连接</Checkbox></Form.Item>
        </Form>
      </Modal>

      <Modal title="生成用户绑定口令" open={modal === 'directBinding'} confirmLoading={working} onCancel={() => setModal(null)} onOk={() => directBindingForm.submit()} okText="生成" cancelText="取消">
        <Form form={directBindingForm} layout="vertical" onFinish={async (values) => {
          const result = await runAction('绑定口令已生成，请由用户在单聊中发送“绑定 口令”', () => apiJson('/api/im/direct-bindings', postBody(values)));
          if (!result) return;
          directBindingForm.resetFields();
          setModal(null);
          setDetail({ title: '一次性绑定口令', content: <Typography.Paragraph copyable={{ text: String((result as { bind_code?: string }).bind_code ?? '') }}>请让用户在对应单聊中发送：绑定 {(result as { bind_code?: string }).bind_code}</Typography.Paragraph> });
        }}>
          <Form.Item name="connection_id" label="单聊连接" rules={[{ required: true }]}><Select options={payload.directIMConnections.map((item) => ({ value: item.connection_id, label: `${item.name}（${item.platform === 'qq' ? 'QQ' : '微信'}）` }))} /></Form.Item>
          <Form.Item name="user_id" label="SmartOps 用户" rules={[{ required: true }]}><Select options={payload.users.filter((item) => item.is_active).map((item) => ({ value: item.id, label: `${item.username}（${item.role === 'system_admin' ? '系统管理员' : '运维人员'}）` }))} /></Form.Item>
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
          <Form.Item name="playbook_id" label="执行剧本" rules={[{ required: true, message: '请选择 AI 推荐的执行剧本' }]}>
            <Select options={approvalPlaybooks.map((item) => ({ value: item.playbook_id, label: `${playbookName(item)} · ${item.risk_label} · ${playbookAuditCategory(item)}` }))} />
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
        <Form form={licenseForm} layout="vertical" initialValues={{ center_version: '0.1.0', asset_count: payload.assets.length }} onFinish={async (values) => {
          const result = await runAction('许可证已激活', () => apiJson('/api/license/activate-key', postBody(values)));
          if (!result) return;
          licenseForm.resetFields();
          setModal(null);
        }}>
          <Form.Item name="license_key" label="许可证 Key" rules={[{ required: true, message: '请输入许可证 Key' }]}><Input.Password /></Form.Item>
          <Form.Item name="machine_fingerprint_hash" label="部署机器标识" rules={[{ required: true, message: '请输入本机稳定标识，例如主机名或部署时配置的机器指纹' }]}><Input placeholder="例如：smartops-center-01" /></Form.Item>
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
  role: AuthUser['role'];
  roleLabel: string;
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
          <Button onClick={() => ctx.setActiveSection('approvals')}>工单审批</Button>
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
    case 'credentials':
      return renderCredentialSection(ctx);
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
    case 'notifications':
      return renderNotificationSettings(ctx);
    case 'license':
      return renderLicense(ctx);
    case 'users':
      return renderUserManagement(ctx);
    case 'settings':
      return renderSystemSettings(ctx);
    case 'audit':
      return renderAudit(ctx);
    case 'overview':
    default:
      return (
        <>
          {renderCommandHero(ctx)}
          {ctx.role === 'system_admin' ? renderFirstUseWizard(ctx) : null}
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
            <Card title="资产与巡检" size="small" loading={loading} extra={<Button size="small" onClick={() => ctx.setActiveSection('collection')}>查看巡检任务</Button>}>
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
  return <AssetManagement
    assets={ctx.payload.assets}
    credentials={ctx.payload.credentials}
    collectionJobs={ctx.payload.collectionJobs}
    collectionRuns={ctx.payload.collectionRuns}
    incidents={ctx.payload.incidents}
    approvals={ctx.payload.approvals}
    actionRuns={ctx.payload.actionRuns}
    role={ctx.role}
    loading={ctx.loading}
    working={ctx.working}
    request={apiJson}
    runAction={ctx.runAction}
    copyText={ctx.copyText}
  />;
}

function renderCredentialSection(ctx: RenderContext) {
  return <CredentialManagement
    credentials={ctx.payload.credentials}
    role={ctx.role}
    loading={ctx.loading}
    working={ctx.working}
    request={apiJson}
    runAction={ctx.runAction}
    copyText={ctx.copyText}
  />;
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
              <Typography.Text type="secondary">{nextStep?.description ?? '可以继续处理事件、工单审批和查看周报。'}</Typography.Text>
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
      description: '安全保存密码、SSH 私钥、Token、API Key、数据库账号或云访问密钥。',
      done: hasCredential,
      actionLabel: '新增',
      action: () => ctx.setActiveSection('credentials'),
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
      title: '新建巡检任务',
      description: '选择资产和巡检模板，形成固定巡检任务。',
      done: hasCollectionJob,
      actionLabel: '新建',
      action: () => ctx.setModal('collection'),
    },
    {
      key: 'collection-run',
      title: '运行巡检',
      description: '运行任务，生成事件和闭环数据。',
      done: hasCollectionRun,
      actionLabel: '去运行',
      action: () => ctx.setActiveSection('collection'),
    },
    {
      key: 'settings',
      title: '配置 AI',
      description: '完成大模型配置后，对事件进行 AI 分析。',
      done: hasAiAnalysis,
      actionLabel: '去配置',
      action: () => ctx.setActiveSection('settings'),
    },
  ];
}

function renderCollection(ctx: RenderContext) {
  return <InspectionManagement
    jobs={ctx.payload.collectionJobs}
    runs={ctx.payload.collectionRuns}
    templates={ctx.payload.collectionTemplates}
    healthPercent={ctx.payload.overview?.collection_summary.health_percent ?? 0}
    role={ctx.role}
    loading={ctx.loading}
    working={ctx.working}
    onCreate={() => ctx.setModal('collection')}
    request={apiJson}
    runAction={ctx.runAction}
  />;
}

function renderIncidentSection(ctx: RenderContext) {
  return <EventCenter
    incidents={ctx.payload.incidents}
    openCount={ctx.payload.overview?.incident_summary.open ?? 0}
    highCount={ctx.payload.overview?.incident_summary.by_severity.high ?? 0}
    aiCount={ctx.payload.overview?.loop_summary.ai_analyses ?? 0}
    role={ctx.role}
    loading={ctx.loading}
    working={ctx.working}
    request={apiJson}
    runAction={ctx.runAction}
    onCreateApproval={ctx.openApprovalModal}
  />;
}

function renderApprovalSection(ctx: RenderContext) {
  return <ApprovalCenter
    approvals={ctx.payload.approvals}
    actionRuns={ctx.payload.actionRuns}
    pendingCount={ctx.payload.overview?.approval_summary.pending ?? 0}
    successRate={ctx.payload.overview?.action_summary.success_rate ?? 0}
    role={ctx.role}
    loading={ctx.loading}
    working={ctx.working}
    request={apiJson}
    runAction={ctx.runAction}
  />;
}

function renderIMChannels(ctx: RenderContext) {
  return <MessageIntegration connections={ctx.payload.directIMConnections} bindings={ctx.payload.directIMBindings} channels={ctx.payload.imChannels} loading={ctx.loading} working={ctx.working} canManage={ctx.role === 'system_admin'} request={apiJson} runAction={ctx.runAction} setModal={ctx.setModal} setDetail={ctx.setDetail} formatTime={formatTime} />;
}

function renderReports(ctx: RenderContext) {
  const { payload, loading, working } = ctx;
  const canManage = ctx.role === 'system_admin' || ctx.role === 'operations_user';
  return (
    <>
      {canManage ? <PageActions>
        <Button type="primary" loading={working} onClick={() => ctx.runAction('周报已生成', () => apiJson('/api/reports/weekly/run', postBody({})))}>生成周报</Button>
      </PageActions> : null}
      <div className="summary-grid">
        <Card size="small" loading={loading}><Statistic title="历史周报" value={payload.weeklyReports.length} /></Card>
        <Card size="small" loading={loading}><Statistic title="发现问题" value={payload.weeklyReports[0]?.stats?.problems_found ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="处理问题" value={payload.weeklyReports[0]?.stats?.problems_handled ?? 0} /></Card>
        <Card size="small" loading={loading}><Statistic title="人工操作" value={payload.weeklyReports[0]?.stats?.manual_operations_count ?? 0} /></Card>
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
              { title: '发现问题', render: (_, row: WeeklyReportRow) => row.stats?.problems_found ?? 0 },
              { title: '处理问题', render: (_, row: WeeklyReportRow) => row.stats?.problems_handled ?? 0 },
              { title: '人工操作', render: (_, row: WeeklyReportRow) => row.stats?.manual_operations_count ?? 0 },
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
  const canManage = ctx.role === 'system_admin';
  const license = payload.overview?.license;
  return (
    <>
      <PageActions>
        {canManage ? <Button type="primary" onClick={() => ctx.setModal('license')}>激活许可证</Button> : null}
        {canManage ? <Button loading={working} onClick={() => ctx.runAction('心跳已发送', () => apiJson('/api/license/heartbeat', postBody({})))}>手动心跳</Button> : null}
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

function renderSystemSettings(ctx: RenderContext) {
  return <SystemSettings
    config={ctx.payload.aiConfig}
    role={ctx.role}
    roleLabel={ctx.roleLabel}
    working={ctx.working}
    request={apiJson}
    runAction={ctx.runAction}
  />;
}

function renderAudit(ctx: RenderContext) {
  return <OperationHistory request={apiJson} />;
}

function renderNotificationSettings(ctx: RenderContext) {
  return <NotificationSettings role={ctx.role} working={ctx.working} request={apiJson} runAction={ctx.runAction} />;
}

function renderUserManagement(ctx: RenderContext) {
  return <UserManagement role={ctx.role} working={ctx.working} request={apiJson} runAction={ctx.runAction} />;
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

async function loadInitialData<T>(label: string, endpoint: string, request: () => Promise<T>, fallback: T, failures: string[]): Promise<T> {
  let attempts = 0;
  while (true) {
    try {
      return await request();
    } catch (err) {
      if (!isTransientLoadFailure(err) || attempts >= INITIAL_LOAD_RETRY_DELAYS_MS.length) {
        const retrySummary = attempts > 0 ? `；已自动重试 ${attempts} 次` : '';
        failures.push(`${label}（${endpoint}）：${errorMessage(err)}${retrySummary}`);
        return fallback;
      }
      await waitForInitialLoadRetry(INITIAL_LOAD_RETRY_DELAYS_MS[attempts]);
      attempts += 1;
    }
  }
}

function isTransientLoadFailure(err: unknown) {
  if (err instanceof TypeError) return true;
  return /请求失败：(502|503|504)/.test(errorMessage(err));
}

function waitForInitialLoadRetry(delayMs: number) {
  return new Promise<void>((resolve) => window.setTimeout(resolve, delayMs));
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
    throw new Error(toCustomerError(detail, response.status));
  }
  if (response.status === 204) return undefined as T;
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
  return formatChinaTime(value);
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
  if (err instanceof TypeError && /failed to fetch|networkerror|load failed/i.test(err.message)) {
    return '网络连接失败：浏览器无法连接本地中心服务；请检查访问地址、网络连接和中心服务状态。';
  }
  return err instanceof Error ? err.message : '操作失败：未获取到可识别的错误信息。';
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
          <div className="auth-heading"><Typography.Title level={3}>登录本地中心</Typography.Title><Typography.Text type="secondary">使用系统管理员或运维人员账号继续</Typography.Text></div>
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

function toCustomerError(detail: string, status?: number) {
  if (detail.includes('AI provider is not configured')) return '托管 AI 服务未启用：请联系 SmartOps 云授权后台开通后再进行事件分析。';
  if (detail.includes('asset has no SSH credential')) return '资产未绑定 SSH 凭据：请先在资产详情的“账号凭据”页签绑定可用凭据，再执行测试、采集或 Playbook。';
  if (detail.includes('凭据已绑定资产，无法删除')) return '凭据仍绑定资产，不能删除。请先在对应资产的“账号凭据”页签解除全部绑定后再删除。';
  if (detail.includes('该资产协议已经存在默认凭据')) return '该资产的此协议已有默认凭据。请保留现有默认项，或先解除后重新添加新的默认绑定。';
  if (detail.includes('SSH credential not found')) return 'SSH 凭据不存在：请检查资产绑定的凭据是否已删除或不可用。';
  if (detail.includes('SSH command failed')) return `SSH 执行失败：${detail.replace('SSH command failed:', '').trim() || '请检查主机网络、端口和凭据。'}`;
  if (detail.includes('license does not allow')) return '当前许可证不允许执行该操作：请检查授权状态、功能开关和资产额度。';
  if (detail.includes('asset limit exceeded')) return '资产数量已达到许可证额度：请清理无效资产或联系服务商扩容。';
  if (detail.includes('license missing')) return '许可证未激活：请先完成授权激活。';
  if (detail.includes('license key not found')) return '许可证 Key 无效：请从 SmartOps 云授权后台复制该客户对应的有效 Key。';
  if (detail.includes('license is not active')) return '许可证当前未启用：请在 SmartOps 云授权后台启用后重试。';
  if (detail.includes('asset count exceeds license limit')) return '资产数量超过许可证额度：请减少资产数或联系服务商扩容。';
  if (detail.includes('cloud activation failed')) return '无法连接 SmartOps 云授权后台：请检查本地中心到云端的内网地址和网络。';
  if (detail.includes('approval request not found')) return '审批单不存在或已被处理，请刷新页面后重试。';
  if (detail.includes('资产仍被巡检任务引用')) return detail;
  if (detail.includes('资产仍关联事件记录')) return detail;
  if (detail.includes('资产仍关联审批或执行记录')) return detail;
  if (detail.includes('资产仍关联巡检日志')) return detail;
  if (status) return httpFailureDiagnostic(status);
  return detail;
}

function httpFailureDiagnostic(status: number) {
  if (status === 400) return '请求失败：400；故障类别：请求参数无效；可能原因：填写内容不符合当前规则。建议处理：检查表单必填项、格式和关联对象后重试。';
  if (status === 401) return '请求失败：401；故障类别：登录状态失效；可能原因：会话已过期或账号状态已变化。建议处理：重新登录后再操作。';
  if (status === 403) return '请求失败：403；故障类别：权限不足；可能原因：当前账号没有该操作权限。建议处理：使用系统管理员账号操作，或联系管理员调整权限。';
  if (status === 404) return '请求失败：404；故障类别：资源不存在；可能原因：对象已删除、地址已变更或服务版本不匹配。建议处理：刷新页面后确认对象仍存在。';
  if (status === 409) return '请求失败：409；故障类别：操作冲突；可能原因：该对象正在被其他操作处理，或状态已发生变化。建议处理：刷新页面确认最新状态后重试。';
  if (status === 422) return '请求失败：422；故障类别：数据校验未通过；可能原因：提交内容缺少必填字段或字段格式不正确。建议处理：检查表单中标记的字段后重试。';
  if (status === 429) return '请求失败：429；故障类别：请求过于频繁；可能原因：短时间内重复提交或服务限流。建议处理：等待片刻后重试，避免重复点击。';
  if (status === 500) return '请求失败：500；故障类别：服务内部异常；可能原因：本地中心后端处理请求时发生异常。建议处理：检查本地中心后端日志，并记录本提示中的模块和接口信息。';
  if (status === 502) return '请求失败：502；故障类别：网关连接异常；可能原因：反向代理无法连接本地中心后端服务，服务可能正在重启或不可用。建议处理：检查中心后端服务状态，等待服务恢复后刷新页面。';
  if (status === 503) return '请求失败：503；故障类别：服务暂不可用；可能原因：中心服务正在启动、维护或资源不足。建议处理：稍后刷新页面；若持续出现，请检查服务状态和资源使用情况。';
  if (status >= 500) return `请求失败：${status}；故障类别：服务端异常；可能原因：本地中心服务暂时无法处理请求。建议处理：检查本地中心服务日志后重试。`;
  return `请求失败：${status}；故障类别：接口调用异常；建议处理：刷新页面后重试，若持续出现请记录模块和接口信息。`;
}

ReactDOM.createRoot(document.getElementById('root')!).render(<App />);
