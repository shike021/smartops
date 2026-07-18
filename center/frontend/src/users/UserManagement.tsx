import { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { KeyRound, Pencil, Plus, RefreshCcw, Trash2 } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;
type UserRole = 'system_admin' | 'operations_user';

type UserRow = {
  id: number;
  username: string;
  role: UserRole;
  role_label: string;
  is_active: boolean;
  is_builtin: boolean;
  is_current: boolean;
  created_at: string;
};

type CreateValues = { username: string; password: string; confirm_password: string; role: UserRole };
type EditValues = { role: UserRole; is_active: boolean };
type ResetValues = { password: string; confirm_password: string };

type Props = {
  role: UserRole;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
};

const roleOptions = [
  { value: 'system_admin', label: '系统管理员' },
  { value: 'operations_user', label: '运维人员' },
];

function jsonRequest(method: 'POST' | 'PATCH', body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function passwordConfirmation(field: string) {
  return ({ getFieldValue }: { getFieldValue: (name: string) => unknown }) => ({
    validator(_: unknown, value: string) {
      if (!value || getFieldValue(field) === value) return Promise.resolve();
      return Promise.reject(new Error('两次输入的密码不一致'));
    },
  });
}

export function UserManagement({ role, working, request, runAction }: Props) {
  const [users, setUsers] = useState<UserRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<'create' | 'edit' | 'reset' | null>(null);
  const [selected, setSelected] = useState<UserRow | null>(null);
  const [createForm] = Form.useForm<CreateValues>();
  const [editForm] = Form.useForm<EditValues>();
  const [resetForm] = Form.useForm<ResetValues>();
  const canManage = role === 'system_admin';

  async function load() {
    setLoading(true);
    try {
      const response = await request<{ items: UserRow[] }>('/api/users');
      setUsers(response.items);
      setLoadError(null);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : '用户列表加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  function openEdit(user: UserRow) {
    setSelected(user);
    editForm.setFieldsValue({ role: user.role, is_active: user.is_active });
    setDialog('edit');
  }

  function openReset(user: UserRow) {
    setSelected(user);
    resetForm.resetFields();
    setDialog('reset');
  }

  async function createUser(values: CreateValues) {
    const result = await runAction(
      '用户已创建',
      () => request<UserRow>('/api/users', jsonRequest('POST', {
        username: values.username,
        password: values.password,
        role: values.role,
      })),
      false,
    );
    if (!result) return;
    setDialog(null);
    createForm.resetFields();
    await load();
  }

  async function updateUser(values: EditValues) {
    if (!selected) return;
    const result = await runAction(
      '用户信息已更新',
      () => request<UserRow>(`/api/users/${selected.id}`, jsonRequest('PATCH', values)),
      false,
    );
    if (!result) return;
    setDialog(null);
    await load();
  }

  async function resetPassword(values: ResetValues) {
    if (!selected) return;
    const result = await runAction(
      '密码已重置，该用户的现有会话已退出',
      () => request<UserRow>(`/api/users/${selected.id}/reset-password`, jsonRequest('POST', { password: values.password })),
      false,
    );
    if (!result) return;
    setDialog(null);
    resetForm.resetFields();
    await load();
  }

  async function deleteUser(user: UserRow) {
    const result = await runAction(
      '用户已删除',
      () => request(`/api/users/${user.id}`, { method: 'DELETE' }),
      false,
    );
    if (result !== null) await load();
  }

  return (
    <section className="feature-page user-management-page">
      <div className="page-heading">
        <div>
          <Typography.Title level={3}>用户管理</Typography.Title>
          <Typography.Paragraph type="secondary">管理本地中心登录账号、身份和启用状态。密码和密钥不会在列表中显示。</Typography.Paragraph>
        </div>
        <Space wrap>
          <Button icon={<RefreshCcw size={16} />} loading={loading} onClick={() => void load()}>刷新</Button>
          {canManage ? <Button type="primary" icon={<Plus size={16} />} onClick={() => setDialog('create')}>新增用户</Button> : null}
        </Space>
      </div>

      {!canManage ? <Alert type="info" showIcon message="只有系统管理员可以管理用户。" /> : null}
      {loadError ? <Alert type="warning" showIcon message={loadError} /> : null}

      <Table<UserRow>
        rowKey="id"
        size="middle"
        loading={loading}
        dataSource={users}
        pagination={{ pageSize: 10, showSizeChanger: false }}
        columns={[
          {
            title: '用户名',
            dataIndex: 'username',
            render: (value: string, user) => (
              <Space size={6} wrap>
                <Typography.Text strong>{value}</Typography.Text>
                {user.is_current ? <Tag color="blue">当前账号</Tag> : null}
                {user.is_builtin ? <Tag>初始账号</Tag> : null}
              </Space>
            ),
          },
          { title: '身份', dataIndex: 'role_label', render: (value: string, user) => <Tag color={user.role === 'system_admin' ? 'green' : 'gold'}>{value}</Tag> },
          { title: '状态', dataIndex: 'is_active', render: (active: boolean) => <Tag color={active ? 'green' : 'default'}>{active ? '已启用' : '已停用'}</Tag> },
          { title: '创建时间', dataIndex: 'created_at', render: (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false }) },
          {
            title: '操作',
            key: 'actions',
            width: 260,
            render: (_, user) => canManage ? (
              <Space size={4} wrap>
                <Tooltip title={user.is_current ? '当前账号不能修改自己的身份或停用状态' : '修改身份和启用状态'}>
                  <Button type="text" icon={<Pencil size={15} />} disabled={user.is_current} onClick={() => openEdit(user)}>编辑</Button>
                </Tooltip>
                <Button type="text" icon={<KeyRound size={15} />} onClick={() => openReset(user)}>重置密码</Button>
                <Popconfirm
                  title="删除用户"
                  description="删除后该用户将无法登录，且不能恢复。"
                  okText="删除"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  disabled={user.is_current || user.is_builtin}
                  onConfirm={() => void deleteUser(user)}
                >
                  <Tooltip title={user.is_builtin ? '初始账号不能删除' : user.is_current ? '不能删除当前账号' : '删除用户'}>
                    <Button type="text" danger icon={<Trash2 size={15} />} disabled={user.is_current || user.is_builtin}>删除用户</Button>
                  </Tooltip>
                </Popconfirm>
              </Space>
            ) : '-',
          },
        ]}
      />

      <Modal title="新增用户" open={dialog === 'create'} confirmLoading={working} okText="创建" cancelText="取消" onCancel={() => setDialog(null)} onOk={() => createForm.submit()}>
        <Form form={createForm} layout="vertical" onFinish={createUser} initialValues={{ role: 'operations_user' }}>
          <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }, { min: 3, message: '用户名至少 3 个字符' }, { pattern: /^[A-Za-z0-9._-]+$/, message: '仅支持字母、数字、点、下划线和连字符' }]}><Input autoComplete="off" /></Form.Item>
          <Form.Item name="role" label="身份" rules={[{ required: true }]}><Select options={roleOptions} /></Form.Item>
          <Form.Item name="password" label="初始密码" rules={[{ required: true, message: '请输入初始密码' }, { min: 8, message: '密码至少 8 个字符' }]}><Input.Password autoComplete="new-password" /></Form.Item>
          <Form.Item name="confirm_password" label="确认密码" dependencies={['password']} rules={[{ required: true, message: '请再次输入密码' }, passwordConfirmation('password')]}><Input.Password autoComplete="new-password" /></Form.Item>
        </Form>
      </Modal>

      <Modal title={`编辑用户：${selected?.username ?? ''}`} open={dialog === 'edit'} confirmLoading={working} okText="保存" cancelText="取消" onCancel={() => setDialog(null)} onOk={() => editForm.submit()}>
        <Form form={editForm} layout="vertical" onFinish={updateUser}>
          <Form.Item name="role" label="身份" rules={[{ required: true }]}><Select options={roleOptions} /></Form.Item>
          <Form.Item name="is_active" label="账号状态" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
        </Form>
      </Modal>

      <Modal title={`重置密码：${selected?.username ?? ''}`} open={dialog === 'reset'} confirmLoading={working} okText="重置密码" cancelText="取消" onCancel={() => setDialog(null)} onOk={() => resetForm.submit()}>
        <Alert className="form-alert" type="warning" showIcon message="重置后，该用户在其他设备上的现有登录会话将立即退出。" />
        <Form form={resetForm} layout="vertical" onFinish={resetPassword}>
          <Form.Item name="password" label="新密码" rules={[{ required: true, message: '请输入新密码' }, { min: 8, message: '密码至少 8 个字符' }]}><Input.Password autoComplete="new-password" /></Form.Item>
          <Form.Item name="confirm_password" label="确认新密码" dependencies={['password']} rules={[{ required: true, message: '请再次输入新密码' }, passwordConfirmation('password')]}><Input.Password autoComplete="new-password" /></Form.Item>
        </Form>
      </Modal>
    </section>
  );
}
