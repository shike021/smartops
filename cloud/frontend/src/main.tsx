import React from 'react';
import ReactDOM from 'react-dom/client';
import { Badge, Button, Card, ConfigProvider, Layout, Menu, Space, Statistic, Table, Tag, Typography } from 'antd';
import { BarChart3, Boxes, Building2, FileKey2, PackageCheck, RadioTower, ScrollText } from 'lucide-react';
import './styles.css';

const licenses = [
  { key: '1', customer: 'Demo Customer', partner: 'Direct', status: 'active', maxAssets: 500 },
  { key: '2', customer: 'Pilot Customer', partner: 'SI Partner', status: 'trial', maxAssets: 100 },
];

const installations = [
  { key: '1', installation: 'inst_000001', version: '0.1.0', assets: 42, heartbeat: 'active' },
  { key: '2', installation: 'inst_000002', version: '0.1.0', assets: 8, heartbeat: 'late' },
];

function App() {
  return (
    <ConfigProvider theme={{ token: { borderRadius: 6, colorPrimary: '#345995' } }}>
      <Layout className="shell">
        <Layout.Sider width={232} className="sider">
          <div className="brand">SmartOps Cloud</div>
          <Menu
            mode="inline"
            defaultSelectedKeys={['dashboard']}
            items={[
              { key: 'dashboard', icon: <BarChart3 size={17} />, label: 'Dashboard' },
              { key: 'customers', icon: <Building2 size={17} />, label: 'Customers' },
              { key: 'licenses', icon: <FileKey2 size={17} />, label: 'Licenses' },
              { key: 'installations', icon: <RadioTower size={17} />, label: 'Installations' },
              { key: 'packages', icon: <PackageCheck size={17} />, label: 'Packages' },
              { key: 'audit', icon: <ScrollText size={17} />, label: 'Cloud Audit' },
            ]}
          />
        </Layout.Sider>
        <Layout>
          <Layout.Header className="header">
            <Space>
              <Badge status="success" text="Authorization service online" />
              <Tag color="blue">Package signing enabled</Tag>
            </Space>
            <Button icon={<Boxes size={16} />}>Release Channel</Button>
          </Layout.Header>
          <Layout.Content className="content">
            <div className="summary-grid">
              <Card size="small"><Statistic title="Licenses" value={2} /></Card>
              <Card size="small"><Statistic title="Installations" value={2} /></Card>
              <Card size="small"><Statistic title="Active Heartbeats" value={1} /></Card>
              <Card size="small"><Statistic title="Signed Packages" value={4} /></Card>
            </div>
            <Typography.Title level={4}>License Operations</Typography.Title>
            <section className="workbench">
              <Card title="Licenses" size="small">
                <Table
                  size="small"
                  pagination={false}
                  dataSource={licenses}
                  columns={[
                    { title: 'Customer', dataIndex: 'customer' },
                    { title: 'Partner', dataIndex: 'partner' },
                    { title: 'Status', dataIndex: 'status', render: (value: string) => <Tag color={value === 'active' ? 'green' : 'blue'}>{value}</Tag> },
                    { title: 'Assets', dataIndex: 'maxAssets' },
                  ]}
                />
              </Card>
              <Card title="Installations" size="small">
                <Table
                  size="small"
                  pagination={false}
                  dataSource={installations}
                  columns={[
                    { title: 'Installation', dataIndex: 'installation' },
                    { title: 'Version', dataIndex: 'version' },
                    { title: 'Assets', dataIndex: 'assets' },
                    { title: 'Heartbeat', dataIndex: 'heartbeat', render: (value: string) => <Tag color={value === 'active' ? 'green' : 'gold'}>{value}</Tag> },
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
