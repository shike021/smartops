import { Button, Form, Input, InputNumber, Space, Tooltip, Typography } from 'antd';
import { Plus, Trash2 } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;

type BatchItem = {
  hostname: string;
  ip: string;
  login_port: number;
  username: string;
  password: string;
};

type BatchCreateResult = {
  batch_id: string;
  asset_ids: string[];
  discovery_job_ids: string[];
};

type Props = {
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
  onCreated: () => Promise<void>;
  onClose: () => void;
};

function jsonRequest(body: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
}

export function AssetBatchEntry({ working, request, runAction, onCreated, onClose }: Props) {
  const [form] = Form.useForm<{ items: BatchItem[] }>();
  const items = Form.useWatch('items', form) ?? [];

  return (
    <Form
      form={form}
      layout="vertical"
      initialValues={{ items: [{ login_port: 22 }] }}
      onFinish={async (values) => {
        const result = await runAction(
          `已保存 ${values.items.length} 台资产，正在探测登录方式`,
          () => request<BatchCreateResult>('/api/assets/batch', jsonRequest(values)),
          false,
        );
        if (result === null) return;
        form.resetFields();
        onClose();
        void onCreated();
      }}
    >
      <div className="asset-batch-heading" aria-hidden="true">
        <span>资产名称</span>
        <span>IP 地址</span>
        <span>登录端口</span>
        <span>登录账号</span>
        <span>登录密码</span>
        <span>操作</span>
      </div>
      <Form.List name="items">
        {(fields, { add, remove }) => (
          <div className="asset-batch-list">
            {fields.map((field, index) => (
              <div className="asset-batch-row" key={field.key}>
                <Form.Item
                  {...field}
                  name={[field.name, 'hostname']}
                  rules={[{ required: true, whitespace: true, message: '请输入资产名称' }]}
                >
                  <Input aria-label={`第 ${index + 1} 行资产名称`} placeholder="例如：生产应用服务器" autoComplete="off" />
                </Form.Item>
                <Form.Item
                  {...field}
                  name={[field.name, 'ip']}
                  rules={[{ required: true, whitespace: true, message: '请输入 IP 地址' }]}
                >
                  <Input aria-label={`第 ${index + 1} 行 IP 地址`} placeholder="例如：192.168.1.10" inputMode="decimal" autoComplete="off" />
                </Form.Item>
                <Form.Item
                  {...field}
                  name={[field.name, 'login_port']}
                  rules={[{ required: true, message: '请输入登录端口' }]}
                >
                  <InputNumber
                    aria-label={`第 ${index + 1} 行登录端口`}
                    min={1}
                    max={65535}
                    precision={0}
                    placeholder="22"
                    className="asset-number-input"
                  />
                </Form.Item>
                <Form.Item
                  {...field}
                  name={[field.name, 'username']}
                  rules={[{ required: true, whitespace: true, message: '请输入登录账号' }]}
                >
                  <Input aria-label={`第 ${index + 1} 行登录账号`} placeholder="例如：root" autoComplete="off" />
                </Form.Item>
                <Form.Item
                  {...field}
                  name={[field.name, 'password']}
                  rules={[{ required: true, message: '请输入登录密码' }]}
                >
                  <Input.Password aria-label={`第 ${index + 1} 行登录密码`} placeholder="登录密码" autoComplete="new-password" />
                </Form.Item>
                <div className="asset-batch-remove">
                  <Tooltip title="删除此行">
                    <Button
                      type="text"
                      danger
                      icon={<Trash2 size={16} />}
                      disabled={fields.length === 1}
                      onClick={() => remove(field.name)}
                    />
                  </Tooltip>
                </div>
              </div>
            ))}
            <Button icon={<Plus size={16} />} onClick={() => add({ login_port: 22 })} disabled={fields.length >= 500}>添加一行</Button>
          </div>
        )}
      </Form.List>
      <div className="asset-batch-footer">
        <Typography.Text type="secondary">共 {items.length} 台</Typography.Text>
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" htmlType="submit" loading={working}>保存并自动探测</Button>
        </Space>
      </div>
    </Form>
  );
}
