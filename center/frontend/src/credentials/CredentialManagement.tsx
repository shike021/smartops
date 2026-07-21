import { useState } from 'react';
import { Button, Empty, Form, Input, Modal, Popconfirm, Select, Space, Table, Tag, TextArea, Tooltip, Typography } from 'antd';
import { ClipboardCopy, KeyRound, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';
import type { CredentialRow } from '../assets/AssetManagement';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;
type CredentialType = 'password' | 'private_key' | 'token' | 'api_key' | 'database' | 'cloud_access_key';
type EditorMode = 'create' | 'edit' | 'rotate';

type CredentialFormValues = {
  name?: string;
  username?: string;
  auth_type: CredentialType;
  password?: string;
  private_key?: string;
  passphrase?: string;
  token?: string;
  api_key?: string;
  database?: string;
  access_key_id?: string;
  secret_access_key?: string;
  session_token?: string;
};

type Props = {
  credentials: CredentialRow[];
  role: 'system_admin' | 'operations_user';
  loading: boolean;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
  copyText: (text: string, labelText?: string) => Promise<void>;
};

const credentialTypeText: Record<CredentialType, string> = {
  password: '密码',
  private_key: 'SSH 私钥',
  token: 'Token',
  api_key: 'API Key',
  database: '数据库账号',
  cloud_access_key: '云访问密钥',
};

function jsonRequest(method: 'POST' | 'PATCH' | 'DELETE', body?: unknown): RequestInit {
  return body === undefined
    ? { method }
    : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function formatTime(value?: string | null) {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

function secretFor(values: CredentialFormValues, authType: CredentialType) {
  switch (authType) {
    case 'password': return { password: values.password ?? '' };
    case 'private_key': return values.passphrase ? { private_key: values.private_key ?? '', passphrase: values.passphrase } : { private_key: values.private_key ?? '' };
    case 'token': return { token: values.token ?? '' };
    case 'api_key': return { api_key: values.api_key ?? '' };
    case 'database': return values.database ? { password: values.password ?? '', database: values.database } : { password: values.password ?? '' };
    case 'cloud_access_key': return values.session_token
      ? { access_key_id: values.access_key_id ?? '', secret_access_key: values.secret_access_key ?? '', session_token: values.session_token }
      : { access_key_id: values.access_key_id ?? '', secret_access_key: values.secret_access_key ?? '' };
  }
}

function SecretFields({ authType }: { authType: CredentialType }) {
  if (authType === 'private_key') {
    return <>
      <Form.Item name="private_key" label="SSH 私钥" rules={[{ required: true, message: '请输入 SSH 私钥' }]}><TextArea rows={6} placeholder="请粘贴 SSH 私钥，保持原格式" autoComplete="new-password" /></Form.Item>
      <Form.Item name="passphrase" label="私钥口令（可选）"><Input.Password autoComplete="new-password" /></Form.Item>
    </>;
  }
  if (authType === 'token') return <Form.Item name="token" label="Token" rules={[{ required: true, message: '请输入 Token' }]}><Input.Password autoComplete="new-password" /></Form.Item>;
  if (authType === 'api_key') return <Form.Item name="api_key" label="API Key" rules={[{ required: true, message: '请输入 API Key' }]}><Input.Password autoComplete="new-password" /></Form.Item>;
  if (authType === 'cloud_access_key') {
    return <>
      <Form.Item name="access_key_id" label="Access Key ID" rules={[{ required: true, message: '请输入 Access Key ID' }]}><Input.Password autoComplete="new-password" /></Form.Item>
      <Form.Item name="secret_access_key" label="Secret Access Key" rules={[{ required: true, message: '请输入 Secret Access Key' }]}><Input.Password autoComplete="new-password" /></Form.Item>
      <Form.Item name="session_token" label="Session Token（可选）"><Input.Password autoComplete="new-password" /></Form.Item>
    </>;
  }
  return <>
    <Form.Item name="password" label={authType === 'database' ? '数据库密码' : '密码'} rules={[{ required: true, message: authType === 'database' ? '请输入数据库密码' : '请输入密码' }]}><Input.Password autoComplete="new-password" /></Form.Item>
    {authType === 'database' ? <Form.Item name="database" label="数据库名称（可选）"><Input.Password autoComplete="new-password" /></Form.Item> : null}
  </>;
}

export function CredentialManagement({ credentials, role, loading, working, request, runAction, copyText }: Props) {
  const [editor, setEditor] = useState<{ mode: EditorMode; credential?: CredentialRow } | null>(null);
  const [form] = Form.useForm<CredentialFormValues>();
  const watchedType = Form.useWatch('auth_type', form);
  const readonly = role !== 'system_admin';
  const authType = watchedType ?? editor?.credential?.auth_type ?? 'password';
  const validAuthType = (Object.keys(credentialTypeText) as CredentialType[]).includes(authType as CredentialType) ? authType as CredentialType : 'password';

  function openEditor(mode: EditorMode, credential?: CredentialRow) {
    form.resetFields();
    if (mode === 'create') form.setFieldsValue({ auth_type: 'password', username: '' });
    if (credential) form.setFieldsValue({ name: credential.name, username: credential.username, auth_type: credential.auth_type as CredentialType });
    setEditor({ mode, credential });
  }

  async function submit(values: CredentialFormValues) {
    if (!editor) return;
    if (editor.mode !== 'create' && !editor.credential) return;
    const type = validAuthType;
    const credentialId = editor.credential?.credential_id;
    let result: unknown;
    if (editor.mode === 'create') {
      result = await runAction('凭据已创建', () => request('/api/credentials', jsonRequest('POST', {
        name: values.name,
        username: values.username ?? '',
        auth_type: type,
        secret: secretFor(values, type),
      })));
    } else if (editor.mode === 'rotate' && credentialId) {
      result = await runAction('凭据已轮换', () => request(`/api/credentials/${credentialId}`, jsonRequest('PATCH', {
        secret: secretFor(values, type),
      })));
    } else if (credentialId) {
      result = await runAction('凭据已更新', () => request(`/api/credentials/${credentialId}`, jsonRequest('PATCH', {
        name: values.name,
        username: values.username ?? '',
      })));
    }
    if (result !== null) setEditor(null);
  }

  return (
    <section className="credential-management" aria-label="账号凭据">
      <div className="credential-toolbar">
        <div>
          <Typography.Title level={4}>账号凭据</Typography.Title>
          <Typography.Text type="secondary">凭据内容仅在保存时提交；列表和编辑界面不会展示或回填密钥。</Typography.Text>
        </div>
        {!readonly ? <Button type="primary" icon={<Plus size={16} />} onClick={() => openEditor('create')}>新增凭据</Button> : null}
      </div>
      <div className="credential-table-pane">
        <Table
          rowKey="credential_id"
          size="small"
          loading={loading}
          pagination={{ size: 'small', pageSize: 20, showSizeChanger: false, showTotal: (total) => `共 ${total} 个凭据` }}
          scroll={{ x: 1180 }}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无账号凭据" /> }}
          dataSource={credentials}
          columns={[
            { title: '名称', dataIndex: 'name', width: 156 },
            { title: '用户名', dataIndex: 'username', width: 130, render: (value: string) => value || '-' },
            { title: '类型', dataIndex: 'auth_type', width: 118, render: (value: CredentialType) => credentialTypeText[value] ?? value },
            { title: '状态', dataIndex: 'is_active', width: 94, render: (value: boolean) => <Tag color={value ? 'green' : 'default'}>{value ? '启用' : '已停用'}</Tag> },
            { title: '配置', dataIndex: 'is_configured', width: 126, render: (value: boolean) => value ? <Tag color="blue">********</Tag> : <Tag>未配置</Tag> },
            { title: '绑定', dataIndex: 'binding_count', width: 76, render: (value: number) => `${value ?? 0} 个` },
            { title: '创建时间', dataIndex: 'created_at', width: 168, render: formatTime },
            { title: '更新时间', dataIndex: 'updated_at', width: 168, render: formatTime },
            {
              title: '操作', fixed: 'right', width: readonly ? 52 : 208,
              render: (_, row: CredentialRow) => <Space size={2}>
                <Tooltip title="复制凭据 ID"><Button type="text" size="small" icon={<ClipboardCopy size={15} />} onClick={() => void copyText(row.credential_id, '凭据 ID')} /></Tooltip>
                {!readonly ? <Tooltip title="编辑安全信息"><Button type="text" size="small" icon={<Pencil size={15} />} onClick={() => openEditor('edit', row)} /></Tooltip> : null}
                {!readonly ? <Tooltip title="轮换密钥"><Button type="text" size="small" icon={<RefreshCw size={15} />} onClick={() => openEditor('rotate', row)} /></Tooltip> : null}
                {!readonly ? <Popconfirm title={row.is_active ? '停用此凭据？' : '启用此凭据？'} description={row.is_active ? '停用后不能新建绑定，已绑定的连接也无法使用。' : '启用后可再次用于资产绑定。'} okText={row.is_active ? '停用' : '启用'} cancelText="取消" onConfirm={() => void runAction(row.is_active ? '凭据已停用' : '凭据已启用', () => request(`/api/credentials/${row.credential_id}`, jsonRequest('PATCH', { is_active: !row.is_active })))}><Tooltip title={row.is_active ? '停用凭据' : '启用凭据'}><Button type="text" size="small" icon={<KeyRound size={15} />} /></Tooltip></Popconfirm> : null}
                {!readonly ? <Popconfirm title="删除此凭据？" description={row.binding_count ? '该凭据已绑定资产，服务端会拒绝删除。请先解除全部绑定。' : '删除后不可恢复。'} okText="删除" cancelText="取消" okButtonProps={{ danger: true }} onConfirm={() => void runAction('凭据已删除', () => request(`/api/credentials/${row.credential_id}`, jsonRequest('DELETE')))}><Tooltip title="删除凭据"><Button type="text" danger size="small" icon={<Trash2 size={15} />} /></Tooltip></Popconfirm> : null}
              </Space>,
            },
          ]}
        />
      </div>
      <Modal
        title={editor?.mode === 'create' ? '新增凭据' : editor?.mode === 'rotate' ? `轮换密钥：${editor.credential?.name ?? ''}` : `编辑凭据：${editor?.credential?.name ?? ''}`}
        open={Boolean(editor)}
        confirmLoading={working}
        okText={editor?.mode === 'rotate' ? '确认轮换' : '保存'}
        cancelText="取消"
        onCancel={() => setEditor(null)}
        onOk={() => form.submit()}
      >
        <Form form={form} layout="vertical" requiredMark={false} onFinish={submit}>
          {editor?.mode !== 'rotate' ? <>
            <Form.Item name="name" label="凭据名称" rules={[{ required: true, message: '请输入凭据名称' }]}><Input /></Form.Item>
            <Form.Item name="username" label="用户名"><Input autoComplete="username" /></Form.Item>
          </> : <Typography.Paragraph type="secondary">请只输入新的密钥内容。旧密钥不会回显，留空的字段不会被保留。</Typography.Paragraph>}
          <Form.Item name="auth_type" label="凭据类型" rules={[{ required: true, message: '请选择凭据类型' }]}>
            <Select disabled={editor?.mode !== 'create'} options={(Object.entries(credentialTypeText) as Array<[CredentialType, string]>).map(([value, label]) => ({ value, label }))} />
          </Form.Item>
          {editor?.mode === 'edit' ? <Typography.Text type="secondary">密钥保持不变。需要更新时请使用“轮换密钥”。</Typography.Text> : <SecretFields authType={validAuthType} />}
        </Form>
      </Modal>
    </section>
  );
}
