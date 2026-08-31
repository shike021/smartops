import { useState } from 'react';
import { Alert, Button, Descriptions, Space, Tabs, Tag, Typography } from 'antd';
import { RefreshCcw, ShieldCheck } from 'lucide-react';
import { RiskPolicySettings } from './RiskPolicySettings';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

export type AIConfigStatus = {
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

type Props = {
  config: AIConfigStatus | null;
  role: 'system_admin' | 'operations_user';
  roleLabel: string;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

function postBody(body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

export function SystemSettings({ config, role, roleLabel, working, request, runAction }: Props) {
  const [testResult, setTestResult] = useState<AIConfigStatus | null>(null);
  const canManage = role === 'system_admin';
  const current = testResult ?? config;

  async function testManagedAI() {
    const result = await runAction(
      '托管 AI 服务检查完成',
      () => request<AIConfigStatus>('/api/ai/test', postBody({})),
      false,
    );
    if (result) setTestResult(result as AIConfigStatus);
  }

  const baseSettings = (
    <section className="system-settings" aria-label="基础设置">
      <div className="settings-section">
        <div className="settings-heading">
          <div>
            <Typography.Title level={5}>中心信息</Typography.Title>
            <Typography.Text type="secondary">当前客户独立部署的 SmartOps 本地中心。</Typography.Text>
          </div>
          <Tag color="green" icon={<ShieldCheck size={13} />}>{roleLabel}</Tag>
        </div>
        <Descriptions bordered size="small" column={{ xs: 1, sm: 2 }}>
          <Descriptions.Item label="产品">SmartOps 本地中心</Descriptions.Item>
          <Descriptions.Item label="运行模式">客户本地独立部署</Descriptions.Item>
          <Descriptions.Item label="当前权限">{roleLabel}</Descriptions.Item>
          <Descriptions.Item label="审批边界">R1 Playbook + 人工审批</Descriptions.Item>
        </Descriptions>
      </div>

      <div className="settings-section">
        <div className="settings-heading">
          <div>
            <Typography.Title level={5}>托管 AI 服务</Typography.Title>
            <Typography.Text type="secondary">模型和供应商凭据由 SmartOps 云授权后台统一托管。</Typography.Text>
          </div>
          {canManage ? <Button icon={<RefreshCcw size={16} />} loading={working} onClick={() => void testManagedAI()}>检查服务</Button> : null}
        </div>
        <Alert
          type={current?.configured ? 'success' : 'warning'}
          showIcon
          message={current?.message ?? '正在读取托管 AI 服务状态'}
        />
        <Descriptions className="system-settings-details" bordered size="small" column={1}>
          <Descriptions.Item label="服务状态">{current?.configured ? '可用' : '待开通'}</Descriptions.Item>
          <Descriptions.Item label="服务提供方">{current?.provider_label ?? 'SmartOps 托管 AI'}</Descriptions.Item>
          <Descriptions.Item label="模型服务">{current?.model_alias ?? '托管模型'}</Descriptions.Item>
          <Descriptions.Item label="凭据可见性">{current?.customer_visible_secret ? '需检查' : '本地中心不可见'}</Descriptions.Item>
        </Descriptions>
      </div>

      <div className="settings-section">
        <div className="settings-heading">
          <div>
            <Typography.Title level={5}>安全边界</Typography.Title>
            <Typography.Text type="secondary">客户浏览器和本地中心不会获得模型供应商密钥。</Typography.Text>
          </div>
        </div>
        <Space direction="vertical" size={10}>
          <Typography.Text>事件分析通过许可证绑定的托管通道调用，云端执行额度、频率和审计控制。</Typography.Text>
          <Typography.Text>敏感运维操作只能通过内置 R1 Playbook 发起，并且必须经过人工审批。</Typography.Text>
          <Typography.Text>系统只保留系统管理员和运维人员两种身份。</Typography.Text>
        </Space>
      </div>
    </section>
  );

  return (
    <Tabs
      className="system-settings-tabs"
      defaultActiveKey="base"
      items={[
        { key: 'base', label: '基础设置', children: baseSettings },
        { key: 'risk', label: '风险策略', children: <RiskPolicySettings working={working} request={request} runAction={runAction} /> },
      ]}
    />
  );
}
