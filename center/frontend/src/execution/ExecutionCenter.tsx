import { useEffect, useMemo, useRef, useState } from 'react';
import { AutoComplete, Button, Form, Input, Tag } from 'antd';
import { Bot, Check, Plus, RefreshCw, Send, UserRound, X } from 'lucide-react';
import type { AssetRow } from '../assets/AssetManagement';
import type { ActionRunRow, ApprovalRow } from '../events/EventApprovalManagement';
import { formatChinaTime } from '../time';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type ExecutionTaskRow = {
  execution_task_id: string;
  description: string;
  asset_id?: string | null;
  asset_resolution?: 'input_match' | 'ai_description' | null;
  objective?: string | null;
  details: string[];
  playbook_id?: string | null;
  risk_level?: string | null;
  status: string;
  runtime_status?: string;
  approval_request_id?: string | null;
  agent_session_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
};

type CreateValues = { asset_ref?: string; description: string };

type Props = {
  assets: AssetRow[];
  approvals: ApprovalRow[];
  actionRuns: ActionRunRow[];
  role: 'system_admin' | 'operations_user';
  loading: boolean;
  request: ApiRequest;
  onCreated: () => Promise<void>;
};

const statusText: Record<string, string> = {
  planning: 'AI 规划中',
  planning_failed: '生成失败',
  unsupported: '暂不支持',
  pending_approval: '待审批',
  pending: '待审批',
  approved: '已批准',
  rejected: '已拒绝',
  queued: '排队中',
  running: '执行中',
  success: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
  partial_failure: '部分失败',
  uncertain: '结果待确认',
};

const terminalStatuses = new Set([
  'planning_failed',
  'unsupported',
  'rejected',
  'success',
  'failed',
  'cancelled',
  'partial_failure',
  'uncertain',
]);

function postBody(body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function statusColor(value: string) {
  if (value === 'success' || value === 'approved') return 'green';
  if (value === 'failed' || value === 'planning_failed' || value === 'rejected' || value === 'cancelled') return 'red';
  if (value === 'pending_approval' || value === 'pending' || value === 'partial_failure' || value === 'unsupported' || value === 'uncertain') return 'gold';
  return 'blue';
}

function newIdempotencyKey() {
  const suffix = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `ui-task-${suffix}`;
}

function actionForTask(task: ExecutionTaskRow, actionRuns: ActionRunRow[]) {
  return actionRuns.find((item) => item.approval_request_id === task.approval_request_id);
}

function approvalForTask(task: ExecutionTaskRow, approvals: ApprovalRow[]) {
  return approvals.find((item) => item.approval_request_id === task.approval_request_id);
}

function taskRuntimeStatus(task: ExecutionTaskRow, approvals: ApprovalRow[], actionRuns: ActionRunRow[]) {
  const approval = approvalForTask(task, approvals);
  const action = actionForTask(task, actionRuns);
  return action?.status ?? approval?.status ?? task.status;
}

export function ExecutionCenter({ assets, approvals, actionRuns, role, loading, request, onCreated }: Props) {
  const [form] = Form.useForm<CreateValues>();
  const [tasks, setTasks] = useState<ExecutionTaskRow[]>([]);
  const [approvalRows, setApprovalRows] = useState(approvals);
  const [actionRows, setActionRows] = useState(actionRuns);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskLoading, setTaskLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [decisionWorking, setDecisionWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState(newIdempotencyKey);
  const firstLoad = useRef(true);
  const threadEnd = useRef<HTMLDivElement | null>(null);

  const loadConversationData = async (silent = false) => {
    if (!silent) setTaskLoading(true);
    try {
      const [taskResponse, approvalResponse, actionResponse] = await Promise.all([
        request<{ items: ExecutionTaskRow[] }>('/api/execution-tasks'),
        request<{ items: ApprovalRow[] }>('/api/approvals'),
        request<{ items: ActionRunRow[] }>('/api/action-runs'),
      ]);
      setTasks(taskResponse.items);
      setApprovalRows(approvalResponse.items);
      setActionRows(actionResponse.items);
      if (firstLoad.current) {
        setSelectedTaskId(taskResponse.items[0]?.execution_task_id ?? null);
        firstLoad.current = false;
      }
      return { tasks: taskResponse.items, approvals: approvalResponse.items, actions: actionResponse.items };
    } catch (reason) {
      if (!silent) setError(reason instanceof Error ? reason.message : '执行任务加载失败');
      return null;
    } finally {
      if (!silent) setTaskLoading(false);
    }
  };

  useEffect(() => {
    void loadConversationData();
  }, []);

  useEffect(() => {
    setApprovalRows(approvals);
  }, [approvals]);

  useEffect(() => {
    setActionRows(actionRuns);
  }, [actionRuns]);

  const selectedTask = useMemo(
    () => tasks.find((task) => task.execution_task_id === selectedTaskId) ?? null,
    [selectedTaskId, tasks],
  );
  const selectedApproval = selectedTask ? approvalForTask(selectedTask, approvalRows) : undefined;
  const selectedAction = selectedTask ? actionForTask(selectedTask, actionRows) : undefined;
  const selectedStatus = selectedTask ? taskRuntimeStatus(selectedTask, approvalRows, actionRows) : null;

  useEffect(() => {
    threadEnd.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [selectedTaskId, selectedStatus, error]);

  useEffect(() => {
    if (!selectedTaskId || (selectedStatus && terminalStatuses.has(selectedStatus))) return;
    let cancelled = false;
    let timer: number | undefined;

    const poll = async () => {
      try {
        const [taskResponse, approvalResponse, actionResponse] = await Promise.all([
          request<{ items: ExecutionTaskRow[] }>('/api/execution-tasks'),
          request<{ items: ApprovalRow[] }>('/api/approvals'),
          request<{ items: ActionRunRow[] }>('/api/action-runs'),
        ]);
        if (cancelled) return;
        setTasks(taskResponse.items);
        setApprovalRows(approvalResponse.items);
        setActionRows(actionResponse.items);
        const task = taskResponse.items.find((item) => item.execution_task_id === selectedTaskId);
        if (!task) return;
        const currentStatus = taskRuntimeStatus(task, approvalResponse.items, actionResponse.items);
        if (terminalStatuses.has(currentStatus)) {
          void onCreated().catch(() => undefined);
          return;
        }
      } catch {
        // 短暂读取失败不改变任务状态，下一轮继续读取。
      }
      if (!cancelled) timer = window.setTimeout(poll, 3000);
    };

    timer = window.setTimeout(poll, 1500);
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [onCreated, request, selectedStatus, selectedTaskId]);

  const startNewConversation = () => {
    form.resetFields();
    setError(null);
    setSelectedTaskId(null);
    setIdempotencyKey(newIdempotencyKey());
  };

  const submitTask = async (values: CreateValues) => {
    setGenerating(true);
    setError(null);
    try {
      const task = await request<ExecutionTaskRow>('/api/execution-tasks', postBody({
        idempotency_key: idempotencyKey,
        asset_ref: values.asset_ref?.trim() || null,
        description: values.description.trim(),
      }));
      setTasks((current) => [task, ...current.filter((item) => item.execution_task_id !== task.execution_task_id)]);
      setSelectedTaskId(task.execution_task_id);
      setIdempotencyKey(newIdempotencyKey());
      form.resetFields();
      await onCreated();
      await loadConversationData(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '任务生成失败，请稍后重试');
      setIdempotencyKey(newIdempotencyKey());
    } finally {
      setGenerating(false);
    }
  };

  const decideApproval = async (action: 'approve' | 'reject') => {
    if (!selectedTask?.approval_request_id) return;
    setDecisionWorking(true);
    setError(null);
    try {
      await request(`/api/approvals/${selectedTask.approval_request_id}/${action}`, postBody({}));
      await loadConversationData(true);
      await onCreated();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '审批操作失败，请稍后重试');
    } finally {
      setDecisionWorking(false);
    }
  };

  const assetOptions = assets.map((asset) => ({
    value: asset.asset_id,
    label: `${asset.hostname}（${asset.ip}）`,
  }));

  return <div className="execution-center execution-chat-shell">
    <aside className="execution-chat-history">
      <div className="execution-history-actions">
        <Button type="primary" block icon={<Plus size={16} />} onClick={startNewConversation}>新建任务</Button>
        <Button aria-label="刷新任务" icon={<RefreshCw size={16} />} loading={taskLoading || loading} onClick={() => void loadConversationData()} />
      </div>
      <div className="execution-history-label">任务记录</div>
      <div className="execution-history-list">
        {tasks.map((task) => {
          const runtimeStatus = taskRuntimeStatus(task, approvalRows, actionRows);
          return <button
            type="button"
            key={task.execution_task_id}
            className={`execution-history-item${selectedTaskId === task.execution_task_id ? ' is-active' : ''}`}
            onClick={() => { setSelectedTaskId(task.execution_task_id); setError(null); }}
          >
            <span className="execution-history-title">{task.objective || task.description}</span>
            <span className="execution-history-meta">
              <Tag color={statusColor(runtimeStatus)}>{statusText[runtimeStatus] ?? runtimeStatus}</Tag>
              <time>{formatChinaTime(task.created_at)}</time>
            </span>
          </button>;
        })}
        {!taskLoading && tasks.length === 0 ? <div className="execution-history-empty">暂无任务记录</div> : null}
      </div>
    </aside>

    <section className="execution-chat-main">
      <div className="execution-chat-thread" aria-live="polite">
        {selectedTask ? <>
          <UserMessage task={selectedTask} />
          <AssistantPlan
            task={selectedTask}
            approval={selectedApproval}
            action={selectedAction}
            runtimeStatus={selectedStatus ?? selectedTask.status}
            canApprove={role === 'system_admin'}
            decisionWorking={decisionWorking}
            onApprove={() => void decideApproval('approve')}
            onReject={() => void decideApproval('reject')}
          />
          {selectedAction ? <ExecutionResult action={selectedAction} /> : null}
        </> : <div className="execution-chat-empty">
          <span className="execution-empty-mark"><Bot size={28} /></span>
          <strong>需要执行什么运维任务？</strong>
          <span>输入自然语言描述，SmartOps 会匹配资产和受控 Playbook。</span>
        </div>}
        {error ? <div className="execution-message execution-message-assistant execution-message-error">
          <span className="execution-message-avatar"><Bot size={17} /></span>
          <div className="execution-message-content">
            <span className="execution-message-role">SmartOps</span>
            <p>{error}</p>
          </div>
        </div> : null}
        {generating ? <div className="execution-message execution-message-assistant">
          <span className="execution-message-avatar"><Bot size={17} /></span>
          <div className="execution-message-content">
            <span className="execution-message-role">SmartOps</span>
            <div className="execution-thinking"><i /><i /><i /> 正在分析任务并匹配执行能力</div>
          </div>
        </div> : null}
        <div ref={threadEnd} />
      </div>

      <Form form={form} className="execution-chat-composer" onFinish={submitTask}>
        <div className="execution-composer-asset">
          <span>目标资产（可选）</span>
          <Form.Item name="asset_ref" noStyle>
            <AutoComplete
              allowClear
              options={assetOptions}
              filterOption={(input, option) => `${option?.value ?? ''} ${option?.label ?? ''}`.toLowerCase().includes(input.toLowerCase())}
              placeholder="输入名称、IP、ID 或标签；留空时由 AI 确认"
            />
          </Form.Item>
        </div>
        <Form.Item name="description" noStyle rules={[{ required: true, whitespace: true, message: '请输入任务描述' }]}>
          <Input.TextArea
            aria-label="任务描述"
            autoSize={{ minRows: 2, maxRows: 7 }}
            maxLength={2000}
            placeholder="描述你希望 SmartOps 执行的任务"
            onPressEnter={(event) => {
              if (!event.shiftKey && !generating) {
                event.preventDefault();
                form.submit();
              }
            }}
          />
        </Form.Item>
        <div className="execution-composer-footer">
          <span>请勿输入密码、API Key、Token 等敏感信息；Enter 发送，Shift + Enter 换行。</span>
          <Button
            type="primary"
            shape="circle"
            aria-label="提交任务"
            title="提交任务"
            icon={<Send size={17} />}
            loading={generating}
            onClick={() => form.submit()}
          />
        </div>
      </Form>
    </section>
  </div>;
}

function UserMessage({ task }: { task: ExecutionTaskRow }) {
  return <div className="execution-message execution-message-user">
    <span className="execution-message-avatar"><UserRound size={17} /></span>
    <div className="execution-message-content">
      <span className="execution-message-role">你</span>
      <p>{task.description}</p>
      {task.asset_id ? <span className="execution-message-context">目标资产：{task.asset_id}</span> : null}
    </div>
  </div>;
}

type AssistantPlanProps = {
  task: ExecutionTaskRow;
  approval?: ApprovalRow;
  action?: ActionRunRow;
  runtimeStatus: string;
  canApprove: boolean;
  decisionWorking: boolean;
  onApprove: () => void;
  onReject: () => void;
};

function AssistantPlan({ task, approval, action, runtimeStatus, canApprove, decisionWorking, onApprove, onReject }: AssistantPlanProps) {
  const unsupported = task.status === 'unsupported';
  const waitingApproval = runtimeStatus === 'pending' || runtimeStatus === 'pending_approval';
  return <div className="execution-message execution-message-assistant">
    <span className="execution-message-avatar"><Bot size={17} /></span>
    <div className="execution-message-content">
      <div className="execution-message-heading">
        <span className="execution-message-role">SmartOps</span>
        <Tag color={statusColor(runtimeStatus)}>{statusText[runtimeStatus] ?? runtimeStatus}</Tag>
      </div>
      <h3>{task.objective || (unsupported ? '当前没有匹配的受控执行能力' : '任务规划结果')}</h3>
      {task.details?.length ? <ol className="execution-detail-list">{task.details.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}</ol> : null}
      <div className="execution-plan-meta">
        <span><small>目标资产</small>{task.asset_id || '未确认'}</span>
        <span><small>执行 Playbook</small>{task.playbook_id || '无'}</span>
        <span><small>风险等级</small>{task.risk_level || '无'}</span>
      </div>
      {waitingApproval ? <div className="execution-approval-box">
        <div>
          <strong>等待人工审批</strong>
          <span>{canApprove ? '确认后将按以上受控方案执行。' : '需要系统管理员批准后才能执行。'}</span>
        </div>
        {canApprove ? <div className="execution-approval-actions">
          <Button icon={<X size={15} />} disabled={decisionWorking} onClick={onReject}>拒绝任务</Button>
          <Button type="primary" icon={<Check size={15} />} loading={decisionWorking} onClick={onApprove}>批准并执行</Button>
        </div> : null}
      </div> : null}
      {runtimeStatus === 'approved' && !action ? <p className="execution-progress-copy">审批已通过，正在创建执行记录…</p> : null}
      {(runtimeStatus === 'queued' || runtimeStatus === 'running') ? <p className="execution-progress-copy">任务正在本地中心执行，结果会自动回传到这里…</p> : null}
      {runtimeStatus === 'rejected' ? <p className="execution-stop-copy">任务已被拒绝，没有执行任何操作。</p> : null}
      {unsupported ? <p className="execution-stop-copy">未创建审批单，也不会执行任何操作。</p> : null}
      {approval?.approval_request_id ? <span className="execution-record-id">审批单：{approval.approval_request_id}</span> : null}
    </div>
  </div>;
}

function ExecutionResult({ action }: { action: ActionRunRow }) {
  const checks = action.verification_result?.checks ?? [];
  const success = action.status === 'success';
  const finished = terminalStatuses.has(action.status);
  return <div className="execution-message execution-message-assistant execution-result-message">
    <span className="execution-message-avatar"><Bot size={17} /></span>
    <div className="execution-message-content">
      <div className="execution-message-heading">
        <span className="execution-message-role">SmartOps</span>
        <Tag color={statusColor(action.status)}>{statusText[action.status] ?? action.status}</Tag>
      </div>
      <h3>{finished ? (success ? '任务执行完成' : '任务执行结束') : '任务执行中'}</h3>
      <div className={`execution-result-summary${success ? ' is-success' : ''}`}>
        <strong>验证结果</strong>
        <span>{action.verification_result?.summary || (finished ? '暂无验证摘要' : '等待执行验证')}</span>
        <small>退出码：{action.exit_code ?? '-'}</small>
      </div>
      {checks.length ? <div className="execution-verification-list">{checks.map((check) => <div key={check.name}>
        <Tag color={statusColor(check.status)}>{statusText[check.status] ?? check.status}</Tag>
        <strong>{check.name}</strong>
        <span>{check.message}</span>
      </div>)}</div> : null}
      {finished ? <div className="execution-output-grid">
        <details open={Boolean(action.stdout)}>
          <summary>标准输出</summary>
          <pre>{action.stdout || '无'}</pre>
        </details>
        {action.stderr ? <details open={!success}>
          <summary>错误输出</summary>
          <pre>{action.stderr}</pre>
        </details> : null}
      </div> : <div className="execution-thinking"><i /><i /><i /> 正在等待本地执行结果</div>}
      <span className="execution-record-id">执行记录：{action.action_run_id}</span>
    </div>
  </div>;
}
