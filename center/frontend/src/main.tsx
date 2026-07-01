import React from 'react';
import ReactDOM from 'react-dom/client';
import { Alert, Badge, Button, Card, ConfigProvider, Layout, Menu, Progress, Space, Table, Tag, Typography } from 'antd';
import { Activity, Bell, CheckCircle2, Database, FileClock, KeyRound, Server, ShieldCheck } from 'lucide-react';
import './styles.css';

const assets = [
  { key: '1', hostname: 'web-gateway-01', ip: '10.0.0.10', type: 'nginx', status: 'healthy' },
  { key: '2', hostname: 'linux-app-02', ip: '10.0.0.22', type: 'host_linux', status: 'warning' },
];

const incidents = [
  { key: '1', title: 'Nginx 5xx response detected', severity: 'high', status: 'waiting_approval' },
  { key: '2', title: 'SSH failed password detected', severity: 'medium', status: 'open' },
];

function App() {
  return (
    <ConfigProvider theme={{ token: { borderRadius: 6, colorPrimary: '#216869' } }}>
      <Layout className="shell">
        <Layout.Sider width={232} className="sider">
          <div className="brand">SmartOps Center</div>
          <Menu
            mode="inline"
            defaultSelectedKeys={['dashboard']}
            items={[
              { key: 'dashboard', icon: <Activity size={17} />, label: 'Dashboard' },
              { key: 'assets', icon: <Server size={17} />, label: 'Assets' },
              { key: 'collection', icon: <Database size={17} />, label: 'Collection' },
              { key: 'incidents', icon: <Bell size={17} />, label: 'Incidents' },
              { key: 'approvals', icon: <CheckCircle2 size={17} />, label: 'Approvals' },
              { key: 'license', icon: <KeyRound size={17} />, label: 'License' },
              { key: 'audit', icon: <FileClock size={17} />, label: 'Audit' },
            ]}
          />
        </Layout.Sider>
        <Layout>
          <Layout.Header className="header">
            <Space>
              <Badge status="success" text="License active" />
              <Tag color="blue">500 asset limit</Tag>
              <Tag color="green">controlled_raw</Tag>
            </Space>
            <Button icon={<ShieldCheck size={16} />}>Policy</Button>
          </Layout.Header>
          <Layout.Content className="content">
            <div className="summary-grid">
              <Card title="Assets" size="small"><Typography.Title level={2}>2 / 500</Typography.Title></Card>
              <Card title="Collection Health" size="small"><Progress percent={96} size="small" /></Card>
              <Card title="Open Incidents" size="small"><Typography.Title level={2}>2</Typography.Title></Card>
              <Card title="Playbook Runs" size="small"><Typography.Title level={2}>1</Typography.Title></Card>
            </div>
            <Alert type="warning" showIcon message="Nginx 5xx response detected on web-gateway-01. R1 Playbook approval is pending." />
            <section className="workbench">
              <Card title="Assets" size="small">
                <Table
                  size="small"
                  pagination={false}
                  dataSource={assets}
                  columns={[
                    { title: 'Hostname', dataIndex: 'hostname' },
                    { title: 'IP', dataIndex: 'ip' },
                    { title: 'Type', dataIndex: 'type' },
                    { title: 'Status', dataIndex: 'status', render: (value: string) => <Tag color={value === 'healthy' ? 'green' : 'gold'}>{value}</Tag> },
                  ]}
                />
              </Card>
              <Card title="Incidents" size="small">
                <Table
                  size="small"
                  pagination={false}
                  dataSource={incidents}
                  columns={[
                    { title: 'Title', dataIndex: 'title' },
                    { title: 'Severity', dataIndex: 'severity', render: (value: string) => <Tag color={value === 'high' ? 'red' : 'orange'}>{value}</Tag> },
                    { title: 'Status', dataIndex: 'status' },
                  ]}
                />
              </Card>
            </section>
          </Layout.Content>
        </Layout>
      </Layout>
    </ConfigProvider>
  );
}

ReactDOM.createRoot(document.getElementById('root')!).render(<App />);
