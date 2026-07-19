import React from 'react';
import { Alert, Button, Card, Space, Table, Tag, Typography } from 'antd';
import { Plus } from 'lucide-react';

type Connection = { connection_id: string; platform: 'qq' | 'wechat'; name: string; enabled: boolean; status: string; has_credentials: boolean; last_error?: string | null };
type Binding = { binding_id: string; username?: string | null; role?: string | null; external_user_id?: string | null; status: string; last_seen_at?: string | null };
type Channel = { channel_id: string; channel_type: string; enabled: boolean; has_signing_secret: boolean };

type Props = {
  connections: Connection[];
  bindings: Binding[];
  channels: Channel[];
  loading: boolean;
  working: boolean;
  canManage: boolean;
  request: (url: string, init?: RequestInit) => Promise<unknown>;
  runAction: (message: string, action: () => Promise<unknown>) => Promise<unknown>;
  setModal: (key: 'im' | 'directIm' | 'directBinding') => void;
  setDetail: (detail: { title: string; content: React.ReactNode }) => void;
  formatTime: (value?: string | null) => string;
};

const postBody = (body: unknown): RequestInit => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export function MessageIntegration({ connections, bindings, channels, loading, working, canManage, request, runAction, setModal, setDetail, formatTime }: Props) {
  const examples = ['查看异常', '分析 inc_xxx', '给出修改建议 inc_xxx', '执行 nginx_config_test inc_xxx', '批准 apr_xxx', '拒绝 apr_xxx'];
  return <>
    <div className="page-actions"><Space wrap>
      <Alert type="info" showIcon message="QQ 和微信采用一对一单聊绑定；飞书、钉钉、企业微信群机器人通知保留为通知通道。" />
      {canManage ? <Button type="primary" icon={<Plus size={16} />} onClick={() => setModal('directIm')}>新增 QQ/微信单聊</Button> : null}
      {canManage ? <Button onClick={() => setModal('directBinding')}>生成绑定口令</Button> : null}
      {canManage ? <Button onClick={() => setModal('im')}>新增通知通道</Button> : null}
    </Space></div>
    <section className="single-panel"><Card title="QQ 与微信单聊" size="small" loading={loading}>
      <Table rowKey="connection_id" size="small" pagination={false} dataSource={connections} columns={[
        { title: '连接名称', dataIndex: 'name' },
        { title: '平台', dataIndex: 'platform', render: (value: string) => value === 'qq' ? 'QQ' : '微信 iLink（Beta）' },
        { title: '凭据', dataIndex: 'has_credentials', render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '已配置' : '待配置'}</Tag> },
        { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={value === 'connected' ? 'green' : value === 'error' ? 'red' : 'gold'}>{value === 'awaiting_qr_scan' ? '等待扫码' : value}</Tag> },
        { title: '错误', dataIndex: 'last_error', render: (value: string | null) => value || '-' },
        { title: '操作', render: (_: unknown, row: Connection) => canManage ? <Space size={6}>
          {row.platform === 'wechat' ? <Button size="small" loading={working} onClick={() => runAction('微信二维码已生成', () => request(`/api/im/direct-connections/${row.connection_id}/wechat/qr`, postBody({}))).then((result) => setDetail({ title: '微信扫码连接', content: <Typography.Paragraph copyable>请使用微信扫描二维码标识：{String((result as { qrcode_url?: string; qrcode?: string }).qrcode_url || (result as { qrcode?: string }).qrcode || '')}</Typography.Paragraph> }))}>开始扫码</Button> : null}
          {row.platform === 'wechat' ? <Button size="small" loading={working} onClick={() => runAction('微信连接状态已刷新', () => request(`/api/im/direct-connections/${row.connection_id}/wechat/qr/poll`, postBody({})))}>检查扫码</Button> : null}
          <Button size="small" danger loading={working} onClick={() => runAction('单聊连接已停用', () => request(`/api/im/direct-connections/${row.connection_id}`, { method: 'DELETE' }))}>删除</Button>
        </Space> : '-'},
      ]} />
    </Card></section>
    <section className="single-panel"><Card title="已绑定人员" size="small" loading={loading}>
      <Table rowKey="binding_id" size="small" pagination={false} dataSource={bindings} columns={[
        { title: '用户', dataIndex: 'username' }, { title: '角色', dataIndex: 'role', render: (value: string) => value === 'system_admin' ? '系统管理员' : '运维人员' },
        { title: '外部账号', dataIndex: 'external_user_id', render: (value: string | null) => value || '等待绑定' },
        { title: '状态', dataIndex: 'status', render: (value: string) => <Tag color={value === 'active' ? 'green' : 'gold'}>{value === 'active' ? '已绑定' : '待绑定'}</Tag> }, { title: '最近消息', dataIndex: 'last_seen_at', render: formatTime },
      ]} />
    </Card></section>
    <section className="im-guide-grid"><Card title="接入能力" size="small" loading={loading}><Space direction="vertical" size={10} className="full-width"><Typography.Text>单聊入口仅能执行 SmartOps 受控指令；测试接口为 <Typography.Text code>/api/im/commands</Typography.Text>。</Typography.Text><Alert type="warning" showIcon message="执行类指令先创建审批；运维人员不能审批，申请人也不能审批自己的请求。" /></Space></Card><Card title="常用指令" size="small" loading={loading}><div className="command-list">{examples.map((item) => <Tag key={item}>{item}</Tag>)}</div></Card></section>
    <section className="single-panel"><Card title="通知通道" size="small" loading={loading}><Table rowKey="channel_id" size="small" pagination={false} dataSource={channels} columns={[
      { title: '通道 ID', dataIndex: 'channel_id' }, { title: '接入方式', dataIndex: 'channel_type' }, { title: '签名密钥', dataIndex: 'has_signing_secret', render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '已配置' : '未配置'}</Tag> }, { title: '状态', dataIndex: 'enabled', render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '已启用' : '已停用'}</Tag> },
      { title: '操作', render: (_: unknown, row: Channel) => canManage ? <Button size="small" loading={working} onClick={() => runAction('测试消息已发送', () => request(`/api/im/channels/${row.channel_id}/test`, postBody({})))}>发送测试</Button> : '-' },
    ]} /></Card></section>
  </>;
}
