import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
  Popconfirm,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import { FlaskConical, LockKeyhole, Save, Send, ShieldCheck } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;
type RunAction = (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
type RiskLevel = 'R0' | 'R1' | 'R2' | 'R3' | 'R4';
type ExecutionRiskLevel = Exclude<RiskLevel, 'R4'>;

type RiskLevelPolicy = {
  level: RiskLevel;
  name: string;
  description: string;
  execution_mode: 'auto' | 'approval' | 'blocked' | 'offline';
  approval_role: 'none' | 'operations_user' | 'system_admin' | 'dual_control' | 'offline';
  max_assets: number;
  max_tool_calls: number;
  grant_ttl_minutes: number;
  max_privilege: 'none' | 'read' | 'controlled_write' | 'privileged';
};

type RiskRule = { rule_id: string; name: string; description: string; locked: boolean };
type RiskPolicyDocument = { schema_version: number; levels: RiskLevelPolicy[]; rules: RiskRule[] };
type PolicyVersion = {
  version: string;
  status: 'draft' | 'published' | 'superseded';
  policy_hash: string;
  document?: RiskPolicyDocument;
  created_at?: string | null;
  published_at?: string | null;
};
type ToolPermission = {
  tool_name: string;
  name: string;
  description: string;
  minimum_risk: string;
  required_privilege: string;
  requires_approval: boolean;
  locked: boolean;
};
type RiskPolicyResponse = {
  published: PolicyVersion & { document: RiskPolicyDocument };
  draft: (PolicyVersion & { document: RiskPolicyDocument }) | null;
  tools: ToolPermission[];
  history: PolicyVersion[];
  security_floor: string;
};
type SimulationResult = {
  effective_risk: ExecutionRiskLevel;
  decision: string;
  factors: Record<string, string>;
  policy_version: string;
  policy_hash: string;
};

type Props = { working: boolean; request: ApiRequest; runAction: RunAction };

const levelColors: Record<RiskLevel, string> = {
  R0: 'green',
  R1: 'blue',
  R2: 'gold',
  R3: 'red',
  R4: 'magenta',
};
const executionLabels = { auto: '自动授权', approval: '审批后执行', blocked: '禁止执行', offline: '线下处置' };
const roleLabels = {
  none: '无需人工审批',
  operations_user: '运维人员或系统管理员',
  system_admin: '系统管理员',
  dual_control: '双人复核后仍不在线执行',
  offline: '线下变更流程',
};
const privilegeLabels = { none: '无执行权限', read: '只读', controlled_write: '受控写入', privileged: '高权限' };

function jsonBody(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  };
}

function cloneLevels(levels: RiskLevelPolicy[]): RiskLevelPolicy[] {
  return levels.map((item) => ({ ...item }));
}

export function RiskPolicySettings({ working, request, runAction }: Props) {
  const [payload, setPayload] = useState<RiskPolicyResponse | null>(null);
  const [levels, setLevels] = useState<RiskLevelPolicy[]>([]);
  const [selectedLevel, setSelectedLevel] = useState<RiskLevel>('R0');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [simulation, setSimulation] = useState<SimulationResult | null>(null);
  const [simulationForm] = Form.useForm();

  const activeVersion = payload?.draft ?? payload?.published;
  const selected = levels.find((item) => item.level === selectedLevel);
  const hasDraft = Boolean(payload?.draft);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const next = await request<RiskPolicyResponse>('/api/settings/risk-policy');
      setPayload(next);
      setLevels(cloneLevels((next.draft ?? next.published).document.levels));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '风险策略加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

  function updateSelected(patch: Partial<RiskLevelPolicy>) {
    setLevels((current) => current.map((item) => item.level === selectedLevel ? { ...item, ...patch } : item));
  }

  async function saveDraft() {
    const result = await runAction(
      '风险策略草稿已保存',
      () => request<RiskPolicyResponse>('/api/settings/risk-policy/draft', jsonBody('PUT', { levels })),
      false,
    );
    if (result) {
      const next = result as RiskPolicyResponse;
      setPayload(next);
      setLevels(cloneLevels((next.draft ?? next.published).document.levels));
    }
  }

  async function publish() {
    const result = await runAction(
      '风险策略已发布',
      () => request<RiskPolicyResponse>('/api/settings/risk-policy/publish', jsonBody('POST')),
      false,
    );
    if (result) {
      const next = result as RiskPolicyResponse;
      setPayload(next);
      setLevels(cloneLevels(next.published.document.levels));
    }
  }

  async function simulate(values: Record<string, unknown>) {
    const result = await runAction(
      '风险策略模拟完成',
      () => request<SimulationResult>('/api/settings/risk-policy/simulate', jsonBody('POST', values)),
      false,
    );
    if (result) setSimulation(result as SimulationResult);
  }

  const approvalRows = useMemo(() => levels.map((item) => ({
    ...item,
    decision: item.level === 'R0' ? '自动授权' : item.level === 'R1' ? '单人审批' : item.level === 'R2' ? '管理员审批' : '不生成执行授权',
  })), [levels]);

  if (loading) return <div className="risk-policy-loading"><Spin tip="正在读取风险策略" /></div>;
  if (error || !payload || !selected) return <Alert type="error" showIcon message="风险策略加载失败" description={error ?? '没有可用的风险策略'} />;

  const levelPanel = (
    <div className="risk-policy-level-layout">
      <div className="risk-level-grid">
        {levels.map((item) => (
          <button
            type="button"
            key={item.level}
            className={`risk-level-card${selectedLevel === item.level ? ' is-selected' : ''}`}
            onClick={() => setSelectedLevel(item.level)}
          >
            <span className="risk-level-card-heading"><Tag color={levelColors[item.level]}>{item.level}</Tag><strong>{item.name}</strong></span>
            <small>{executionLabels[item.execution_mode]}</small>
            <span>{item.description}</span>
          </button>
        ))}
      </div>
      <Card className="risk-level-editor" title={`${selected.level} · ${selected.name}`} extra={<Tag icon={<LockKeyhole size={12} />}>安全基线锁定</Tag>}>
        <Alert className="risk-policy-inline-alert" type="info" showIcon message="名称、说明和限额可以调整；执行模式、审批角色和最高权限不可降低。" />
        <Form layout="vertical">
          <div className="risk-policy-form-grid">
            <Form.Item label="等级名称"><Input value={selected.name} maxLength={32} onChange={(event) => updateSelected({ name: event.target.value })} /></Form.Item>
            <Form.Item label="执行模式"><Input value={executionLabels[selected.execution_mode]} disabled /></Form.Item>
            <Form.Item className="risk-policy-form-wide" label="等级说明"><Input.TextArea value={selected.description} rows={3} maxLength={240} showCount onChange={(event) => updateSelected({ description: event.target.value })} /></Form.Item>
            <Form.Item label="审批角色"><Input value={roleLabels[selected.approval_role]} disabled /></Form.Item>
            <Form.Item label="最高权限"><Input value={privilegeLabels[selected.max_privilege]} disabled /></Form.Item>
            <Form.Item label="单任务资产上限">
              <InputNumber min={selected.level === 'R0' ? 1 : selected.level === 'R1' || selected.level === 'R2' ? 1 : 0} max={selected.level === 'R0' ? 1 : selected.level === 'R1' ? 10 : selected.level === 'R2' ? 50 : 0} disabled={selected.level === 'R3' || selected.level === 'R4'} value={selected.max_assets} onChange={(value) => updateSelected({ max_assets: value ?? 0 })} />
            </Form.Item>
            <Form.Item label="最大工具调用次数"><InputNumber min={selected.level === 'R3' || selected.level === 'R4' ? 0 : 1} max={16} disabled={selected.level === 'R3' || selected.level === 'R4'} value={selected.max_tool_calls} onChange={(value) => updateSelected({ max_tool_calls: value ?? 0 })} /></Form.Item>
            <Form.Item label="执行授权有效期（分钟）"><InputNumber min={selected.level === 'R3' || selected.level === 'R4' ? 0 : 1} max={15} disabled={selected.level === 'R3' || selected.level === 'R4'} value={selected.grant_ttl_minutes} onChange={(value) => updateSelected({ grant_ttl_minutes: value ?? 0 })} /></Form.Item>
          </div>
        </Form>
      </Card>
    </div>
  );

  const rulesPanel = (
    <Table
      rowKey="rule_id"
      pagination={false}
      dataSource={(activeVersion ?? payload.published).document.rules}
      columns={[
        { title: '规则', dataIndex: 'name', width: 220 },
        { title: '判定逻辑', dataIndex: 'description' },
        { title: '状态', dataIndex: 'locked', width: 120, render: () => <Tag icon={<LockKeyhole size={12} />} color="blue">系统锁定</Tag> },
      ]}
    />
  );

  const approvalPanel = (
    <Table
      rowKey="level"
      pagination={false}
      dataSource={approvalRows}
      columns={[
        { title: '风险等级', dataIndex: 'level', width: 110, render: (value: RiskLevel) => <Tag color={levelColors[value]}>{value}</Tag> },
        { title: '处理方式', dataIndex: 'decision', width: 180 },
        { title: '权责人', dataIndex: 'approval_role', render: (value: keyof typeof roleLabels) => roleLabels[value] },
        { title: '执行授权', dataIndex: 'execution_mode', width: 150, render: (value: keyof typeof executionLabels) => executionLabels[value] },
      ]}
    />
  );

  const toolsPanel = payload.tools.length ? (
    <>
      <Alert className="risk-policy-inline-alert" type="info" showIcon message="工具最低风险由 Tool Registry 注册信息决定，页面只能查看，不能降低。" />
      <Table
        rowKey="tool_name"
        size="small"
        dataSource={payload.tools}
        pagination={{ pageSize: 8, showSizeChanger: false }}
        columns={[
          { title: '工具', dataIndex: 'name', width: 210 },
          { title: '工具标识', dataIndex: 'tool_name', width: 220, render: (value: string) => <Typography.Text code>{value}</Typography.Text> },
          { title: '说明', dataIndex: 'description' },
          { title: '最低风险', dataIndex: 'minimum_risk', width: 100, render: (value: string) => <Tag color={value === 'dynamic' ? 'purple' : levelColors[value as RiskLevel]}>{value === 'dynamic' ? '动态评估' : value}</Tag> },
          { title: '权限', dataIndex: 'required_privilege', width: 120, render: (value: keyof typeof privilegeLabels) => privilegeLabels[value] ?? value },
        ]}
      />
    </>
  ) : <Empty description="暂无已注册执行工具" />;

  const simulationPanel = (
    <div className="risk-simulation-grid">
      <Card title="模拟输入" extra={<FlaskConical size={17} />}>
        <Form form={simulationForm} layout="vertical" initialValues={{ suggested_risk: 'R0', tool_risk: 'R0', command_policy_risk: 'R0', asset_criticality_risk: 'R0', actor_permission_risk: 'R0', asset_count: 1, use_draft: hasDraft }} onFinish={(values) => void simulate(values)}>
          {[
            ['suggested_risk', 'AI 建议风险'],
            ['tool_risk', '工具最低风险'],
            ['command_policy_risk', '命令权限风险'],
            ['asset_criticality_risk', '资产重要性风险'],
            ['actor_permission_risk', '操作者权限风险'],
          ].map(([name, label]) => <Form.Item key={name} name={name} label={label}><Select options={['R0', 'R1', 'R2', 'R3'].map((value) => ({ value, label: value }))} /></Form.Item>)}
          <Form.Item name="asset_count" label="目标资产数量"><InputNumber min={1} max={1000} /></Form.Item>
          <Form.Item name="use_draft" label="模拟版本"><Select options={[{ value: false, label: `已发布 ${payload.published.version}` }, ...(hasDraft ? [{ value: true, label: `草稿 ${payload.draft?.version}` }] : [])]} /></Form.Item>
          <Button type="primary" htmlType="submit" icon={<FlaskConical size={16} />}>运行模拟</Button>
        </Form>
      </Card>
      <Card title="裁定结果">
        {simulation ? (
          <div className="risk-simulation-result">
            <Tag className="risk-simulation-level" color={levelColors[simulation.effective_risk]}>{simulation.effective_risk}</Tag>
            <Typography.Title level={4}>{simulation.decision}</Typography.Title>
            <Typography.Text type="secondary">策略版本：{simulation.policy_version}</Typography.Text>
            <Descriptions bordered size="small" column={1}>
              {Object.entries(simulation.factors).map(([name, value]) => <Descriptions.Item key={name} label={name}>{value}</Descriptions.Item>)}
            </Descriptions>
          </div>
        ) : <Empty description="填写条件并运行模拟后显示裁定结果" />}
      </Card>
    </div>
  );

  const historyPanel = (
    <Table
      rowKey="version"
      pagination={false}
      dataSource={payload.history}
      columns={[
        { title: '版本', dataIndex: 'version', width: 180 },
        { title: '状态', dataIndex: 'status', width: 120, render: (value: string) => <Tag color={value === 'published' ? 'green' : value === 'draft' ? 'blue' : 'default'}>{value === 'published' ? '已发布' : value === 'draft' ? '草稿' : '已归档'}</Tag> },
        { title: '策略摘要', dataIndex: 'policy_hash', render: (value: string) => <Typography.Text code>{value.slice(0, 16)}</Typography.Text> },
        { title: '发布时间', dataIndex: 'published_at', render: (value: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '-' },
      ]}
    />
  );

  return (
    <section className="risk-policy-settings" aria-label="风险策略">
      <div className="risk-policy-toolbar">
        <div>
          <Space wrap>
            <Typography.Title level={5}>R0–R4 风险策略</Typography.Title>
            <Tag color="green" icon={<ShieldCheck size={13} />}>已发布 {payload.published.version}</Tag>
            {payload.draft ? <Tag color="blue">草稿 {payload.draft.version}</Tag> : null}
          </Space>
          <Typography.Text type="secondary">统一管理风险定义、审批边界和执行授权限额。</Typography.Text>
        </div>
        <Space>
          <Button icon={<Save size={16} />} loading={working} onClick={() => void saveDraft()}>保存草稿</Button>
          <Popconfirm
            title="发布风险策略"
            description="发布后仅影响后续新建任务，已有审批和执行授权仍使用原策略快照。"
            okText="确认发布"
            cancelText="取消"
            disabled={!hasDraft}
            onConfirm={() => void publish()}
          >
            <Button type="primary" icon={<Send size={16} />} loading={working} disabled={!hasDraft}>发布策略</Button>
          </Popconfirm>
        </Space>
      </div>
      <Alert type="warning" showIcon message={payload.security_floor} />
      <Tabs
        className="risk-policy-tabs"
        defaultActiveKey="levels"
        items={[
          { key: 'levels', label: '风险等级', children: levelPanel },
          { key: 'rules', label: '判定规则', children: rulesPanel },
          { key: 'approval', label: '审批矩阵', children: approvalPanel },
          { key: 'tools', label: '工具权限', children: toolsPanel },
          { key: 'simulation', label: '策略模拟', children: simulationPanel },
          { key: 'history', label: '版本记录', children: historyPanel },
        ]}
      />
    </section>
  );
}
