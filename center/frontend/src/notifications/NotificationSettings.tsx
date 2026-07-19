import { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Empty,
  Form,
  Input,
  InputNumber,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd';
import { Plus, RefreshCcw, Send, Settings2, Trash2 } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

type SMTPConfiguration = {
  configured: boolean;
  host: string;
  port: number;
  tls_mode: 'none' | 'starttls' | 'smtps';
  username?: string | null;
  sender: string;
  reply_to?: string | null;
  enabled: boolean;
  password_configured: boolean;
};

type NotificationPolicies = {
  recipient_groups: Record<string, string[]>;
  event_groups: Record<string, string[]>;
  enabled_events: Record<string, boolean>;
};

type DeliveryRow = {
  delivery_id: string;
  event_type: string;
  recipient_count: number;
  subject: string;
  status: string;
  attempts: number;
  last_error_type?: string | null;
  created_at: string;
  delivered_at?: string | null;
};

type SMTPFormValues = Omit<SMTPConfiguration, 'configured' | 'password_configured'> & {
  password?: string;
  test_recipient?: string;
};

type PolicyFormValues = {
  groups: Array<{ name: string; recipients: string }>;
  enabled_events: Record<string, boolean>;
  event_groups: Record<string, string[]>;
};

type Props = {
  role: 'system_admin' | 'operations_user';
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

const eventOptions = [
  { key: 'high_incident', label: '高危事件', description: '巡检发现新的高危或严重事件时通知。' },
  { key: 'pending_approval', label: '待审批', description: '新的 Playbook 审批请求创建时通知。' },
  { key: 'action_result', label: '执行结果', description: '审批后的操作执行完成时通知。' },
  { key: 'weekly_report', label: '周报', description: '周报生成后发送完整报告。' },
] as const;

const eventText: Record<string, string> = Object.fromEntries(eventOptions.map((item) => [item.key, item.label]));
const deliveryStatusText: Record<string, string> = {
  pending: '待发送',
  sending: '发送中',
  retryable: '等待重试',
  delivered: '已送达',
  failed: '失败',
};

function jsonRequest(method: 'PUT' | 'POST', body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function statusColor(status: string) {
  if (status === 'delivered') return 'green';
  if (status === 'failed') return 'red';
  if (status === 'retryable') return 'gold';
  return 'blue';
}

function policyFormValue(policies: NotificationPolicies): PolicyFormValues {
  return {
    groups: Object.entries(policies.recipient_groups).map(([name, recipients]) => ({ name, recipients: recipients.join(', ') })),
    enabled_events: policies.enabled_events,
    event_groups: policies.event_groups,
  };
}

function policyPayload(values: PolicyFormValues): NotificationPolicies {
  const recipientGroups = Object.fromEntries(
    (values.groups ?? []).map((group) => [
      group.name.trim(),
      group.recipients.split(/[,，;；\s]+/).map((item) => item.trim()).filter(Boolean),
    ]),
  );
  return {
    recipient_groups: recipientGroups,
    event_groups: values.event_groups ?? {},
    enabled_events: values.enabled_events ?? {},
  };
}

export function NotificationSettings({ role, working, request, runAction }: Props) {
  const [smtpForm] = Form.useForm<SMTPFormValues>();
  const [policyForm] = Form.useForm<PolicyFormValues>();
  const [configuration, setConfiguration] = useState<SMTPConfiguration | null>(null);
  const [deliveries, setDeliveries] = useState<DeliveryRow[]>([]);
  const [groupNames, setGroupNames] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const readonly = role !== 'system_admin';

  async function load() {
    setLoading(true);
    try {
      const [smtp, policies, deliveryResponse] = await Promise.all([
        request<SMTPConfiguration>('/api/notification-channels/smtp'),
        request<NotificationPolicies>('/api/notification-policies'),
        request<{ items: DeliveryRow[] }>('/api/notification-deliveries'),
      ]);
      setConfiguration(smtp);
      setDeliveries(deliveryResponse.items);
      setGroupNames(Object.keys(policies.recipient_groups));
      smtpForm.setFieldsValue({
        host: smtp.host,
        port: smtp.port,
        tls_mode: smtp.tls_mode,
        username: smtp.username,
        sender: smtp.sender,
        reply_to: smtp.reply_to,
        enabled: smtp.enabled,
        password: undefined,
      });
      policyForm.setFieldsValue(policyFormValue(policies));
      setLoadError(null);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : '通知设置加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function saveSMTP(values: SMTPFormValues) {
    const { test_recipient: _testRecipient, ...payload } = values;
    if (!payload.password?.trim()) delete payload.password;
    const result = await runAction(
      'SMTP 配置已保存',
      () => request<SMTPConfiguration>('/api/notification-channels/smtp', jsonRequest('PUT', payload)),
      false,
    );
    if (result) await load();
  }

  async function testSMTP() {
    const recipient = smtpForm.getFieldValue('test_recipient')?.trim();
    await runAction(
      recipient ? '测试邮件已发送' : 'SMTP 连接测试成功',
      () => request('/api/notification-channels/smtp/test', jsonRequest('POST', { recipient: recipient || null })),
      false,
    );
    await load();
  }

  async function savePolicies(values: PolicyFormValues) {
    const result = await runAction(
      '邮件通知策略已保存',
      () => request('/api/notification-policies', jsonRequest('PUT', policyPayload(values))),
      false,
    );
    if (result) await load();
  }

  async function retryDelivery(delivery: DeliveryRow) {
    await runAction(
      '邮件已重新进入发送队列',
      () => request(`/api/notification-deliveries/${delivery.delivery_id}/retry`, jsonRequest('POST', {})),
      false,
    );
    await load();
  }

  return (
    <section className="notification-settings" aria-label="通知设置">
      {loadError ? <Alert type="error" showIcon message={loadError} action={<Button size="small" onClick={() => void load()}>重新加载</Button>} /> : null}

      <div className="settings-section">
        <div className="settings-heading">
          <div>
            <Typography.Title level={5}>SMTP 邮件服务器</Typography.Title>
            <Typography.Text type="secondary">密码使用本地中心主密钥加密保存，页面不会读取或展示原密码。</Typography.Text>
          </div>
          <Tag color={configuration?.enabled ? 'green' : 'default'}>{configuration?.enabled ? '已启用' : '未启用'}</Tag>
        </div>
        <Form form={smtpForm} layout="vertical" className="smtp-settings-form" disabled={readonly} onFinish={(values) => void saveSMTP(values)}>
          <Form.Item name="host" label="服务器地址" rules={[{ required: true, message: '请输入 SMTP 服务器地址' }]}><Input placeholder="smtp.example.com" /></Form.Item>
          <Form.Item name="port" label="端口" rules={[{ required: true }]}><InputNumber min={1} max={65535} className="full-width" /></Form.Item>
          <Form.Item name="tls_mode" label="连接安全" rules={[{ required: true }]}>
            <Select options={[{ value: 'starttls', label: 'STARTTLS' }, { value: 'smtps', label: 'SMTPS' }, { value: 'none', label: '无加密' }]} />
          </Form.Item>
          <Form.Item name="username" label="登录账号"><Input autoComplete="off" placeholder="可选" /></Form.Item>
          <Form.Item name="password" label="登录密码" extra={configuration?.password_configured ? '已配置，留空表示不修改' : '使用账号认证时必须填写'}>
            <Input.Password autoComplete="new-password" placeholder={configuration?.password_configured ? '已安全保存' : '请输入密码'} />
          </Form.Item>
          <Form.Item name="sender" label="发件地址" rules={[{ required: true, type: 'email', message: '请输入有效的发件地址' }]}><Input /></Form.Item>
          <Form.Item name="reply_to" label="回复地址" rules={[{ type: 'email', message: '请输入有效的回复地址' }]}><Input placeholder="可选" /></Form.Item>
          <Form.Item name="enabled" label="启用邮件发送" valuePropName="checked"><Switch /></Form.Item>
          <Form.Item name="test_recipient" label="测试收件地址" rules={[{ type: 'email', message: '请输入有效的测试收件地址' }]}><Input placeholder="留空时只测试连接和认证" /></Form.Item>
          <div className="settings-actions">
            <Button icon={<Send size={16} />} disabled={readonly || !configuration?.configured} loading={working} onClick={() => void testSMTP()}>测试连接</Button>
            <Button type="primary" htmlType="submit" icon={<Settings2 size={16} />} disabled={readonly} loading={working}>保存配置</Button>
          </div>
        </Form>
      </div>

      <div className="settings-section">
        <div className="settings-heading">
          <div>
            <Typography.Title level={5}>收件组与通知策略</Typography.Title>
            <Typography.Text type="secondary">先维护收件组，再指定各类运维消息发送到哪些组。</Typography.Text>
          </div>
        </div>
        <Form
          form={policyForm}
          layout="vertical"
          disabled={readonly}
          onValuesChange={(_, values: PolicyFormValues) => {
            setGroupNames((values.groups ?? []).map((item) => item.name?.trim()).filter(Boolean));
          }}
          onFinish={(values) => void savePolicies(values)}
        >
          <Form.List name="groups">
            {(fields, { add, remove }) => (
              <div className="recipient-groups">
                <div className="recipient-group-heading"><strong>收件组</strong><Button size="small" icon={<Plus size={15} />} onClick={() => add({ name: '', recipients: '' })}>新增收件组</Button></div>
                {fields.length === 0 ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无收件组" /> : null}
                {fields.map((field) => (
                  <div className="recipient-group-row" key={field.key}>
                    <Form.Item {...field} name={[field.name, 'name']} label="组名称" rules={[{ required: true, message: '请输入组名称' }]}><Input /></Form.Item>
                    <Form.Item {...field} name={[field.name, 'recipients']} label="收件地址" rules={[{ required: true, message: '请输入至少一个收件地址' }]}><Input placeholder="多个地址用逗号分隔" /></Form.Item>
                    <Button className="recipient-group-remove" danger type="text" icon={<Trash2 size={16} />} aria-label="删除收件组" onClick={() => remove(field.name)} />
                  </div>
                ))}
              </div>
            )}
          </Form.List>

          <div className="notification-policy-list">
            {eventOptions.map((event) => (
              <div className="notification-policy-row" key={event.key}>
                <div className="policy-copy"><strong>{event.label}</strong><Typography.Text type="secondary">{event.description}</Typography.Text></div>
                <Form.Item name={['enabled_events', event.key]} valuePropName="checked" noStyle><Switch aria-label={`启用${event.label}通知`} /></Form.Item>
                <Form.Item name={['event_groups', event.key]} noStyle><Select mode="multiple" placeholder="选择收件组" options={groupNames.map((name) => ({ value: name, label: name }))} /></Form.Item>
              </div>
            ))}
          </div>
          <div className="settings-actions"><Button type="primary" htmlType="submit" disabled={readonly} loading={working}>保存通知策略</Button></div>
        </Form>
      </div>

      <div className="settings-section">
        <div className="settings-heading">
          <div><Typography.Title level={5}>发送记录</Typography.Title><Typography.Text type="secondary">系统最多自动重试四次，失败记录只展示错误类型，不展示凭据和邮件正文。</Typography.Text></div>
          <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={() => void load()}>刷新</Button>
        </div>
        <Table
          rowKey="delivery_id"
          size="small"
          loading={loading}
          dataSource={deliveries}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无邮件发送记录" /> }}
          scroll={{ x: 860 }}
          pagination={{ pageSize: 10, showSizeChanger: false, showTotal: (total) => `共 ${total} 条` }}
          columns={[
            { title: '创建时间', dataIndex: 'created_at', width: 168, render: (value: string) => new Date(value).toLocaleString('zh-CN') },
            { title: '类型', dataIndex: 'event_type', width: 100, render: (value: string) => eventText[value] ?? value },
            { title: '主题', dataIndex: 'subject', ellipsis: true },
            { title: '收件数', dataIndex: 'recipient_count', width: 82 },
            { title: '状态', dataIndex: 'status', width: 100, render: (value: string) => <Tag color={statusColor(value)}>{deliveryStatusText[value] ?? value}</Tag> },
            { title: '尝试次数', dataIndex: 'attempts', width: 92 },
            { title: '失败类型', dataIndex: 'last_error_type', width: 140, render: (value?: string | null) => value ?? '-' },
            { title: '操作', width: 88, render: (_, row: DeliveryRow) => row.status === 'failed' && !readonly ? <Button size="small" loading={working} onClick={() => void retryDelivery(row)}>重新发送</Button> : '-' },
          ]}
        />
      </div>
    </section>
  );
}
