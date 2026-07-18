import { useEffect, useMemo, useState } from 'react';
import { Alert, Button, Descriptions, Segmented, Space, Steps, Table, Tag, Tooltip, Typography, Upload } from 'antd';
import type { UploadProps } from 'antd';
import { CheckCircle2, Clock3, Download, FileSpreadsheet, RefreshCcw, UploadCloud } from 'lucide-react';

type ApiRequest = <T>(url: string, options?: RequestInit) => Promise<T>;
type ImportMode = 'create' | 'update';
type ImportStatus = 'previewed' | 'expired' | 'committing' | 'committed' | 'failed';

type ImportRow = {
  row_number: number;
  action: ImportMode;
  status: 'valid' | 'invalid';
  errors: string[];
  asset: {
    asset_id: string;
    hostname: string;
    ip: string;
    ssh_port: number | null;
    platform_id: string;
    node_path: string;
    os_type: string;
    tags: string[];
    credential_id: string;
  };
};

type ImportPreview = {
  import_id: string;
  mode: ImportMode;
  status: ImportStatus;
  rows: ImportRow[];
  summary: { total: number; valid: number; invalid: number; create: number; update: number };
  created_at: string;
  expires_at: string;
  committed_at: string | null;
  asset_ids: string[];
};

type ImportCommit = ImportPreview & { created: number; updated: number };

type Props = {
  open: boolean;
  working: boolean;
  request: ApiRequest;
  runAction: (successMessage: string, action: () => Promise<unknown>, refresh?: boolean) => Promise<unknown>;
  onImported: () => Promise<void>;
  onClose: () => void;
};

const maxUploadBytes = 5 * 1024 * 1024;
const importSteps = ['下载模板', '上传预检', '修正错误', '确认导入'];
const importStatusText: Record<ImportStatus, string> = {
  previewed: '可提交',
  expired: '已到期',
  committing: '提交中',
  committed: '已完成',
  failed: '提交失败',
};

function expiryText(expiresAt: string, now: number) {
  const remaining = Math.max(0, new Date(expiresAt).getTime() - now);
  if (!remaining) return '预检已到期，请重新上传。';
  const minutes = Math.floor(remaining / 60000);
  const seconds = Math.floor((remaining % 60000) / 1000);
  return `预检将在 ${minutes} 分 ${String(seconds).padStart(2, '0')} 秒后到期。`;
}

function safeFileName(value: string | null) {
  const match = value?.match(/filename\*?=(?:UTF-8''|\")?([^;\"]+)/i);
  return match?.[1] ? decodeURIComponent(match[1].trim()) : '资产导入模板';
}

export function AssetImportWizard({ open, working, request, runAction, onImported, onClose }: Props) {
  const [mode, setMode] = useState<ImportMode>('create');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [step, setStep] = useState(0);
  const [downloading, setDownloading] = useState<'csv' | 'xlsx' | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [now, setNow] = useState(Date.now());
  const [result, setResult] = useState<ImportCommit | null>(null);

  const canCommit = Boolean(
    preview
    && preview.status === 'previewed'
    && preview.summary.invalid === 0
    && new Date(preview.expires_at).getTime() > now,
  );
  const currentStep = result ? 3 : step;
  const expiry = useMemo(() => preview ? expiryText(preview.expires_at, now) : '', [now, preview]);
  const previewMessage = preview?.status === 'previewed'
    ? expiry
    : preview?.status === 'expired'
      ? '预检已到期，请重新上传。'
      : preview?.status === 'failed'
        ? '本次提交已失败并终结，请重新上传预检。'
        : preview?.status === 'committing'
          ? '导入正在提交，请稍后刷新状态。'
          : '资产导入已经完成。';

  useEffect(() => {
    if (!preview || preview.status !== 'previewed') return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [preview]);

  useEffect(() => {
    if (preview && new Date(preview.expires_at).getTime() <= now && preview.status === 'previewed') {
      setPreview((current) => current ? { ...current, status: 'expired' } : current);
    }
  }, [now, preview]);

  useEffect(() => {
    if (open) return;
    setMode('create');
    setSelectedFile(null);
    setUploadError(null);
    setPreview(null);
    setStep(0);
    setResult(null);
  }, [open]);

  async function downloadTemplate(format: 'csv' | 'xlsx') {
    setDownloading(format);
    try {
      const response = await fetch(`/api/assets/import-template?format=${format}`);
      if (!response.ok) throw new Error('模板下载失败，请稍后重试。');
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = safeFileName(response.headers.get('content-disposition'));
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setStep(1);
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '模板下载失败，请稍后重试。');
    } finally {
      setDownloading(null);
    }
  }

  const beforeUpload: UploadProps['beforeUpload'] = (file) => {
    const allowed = /\.(csv|xlsx)$/i.test(file.name);
    if (!allowed) {
      setUploadError('仅支持 CSV 或 XLSX 文件。');
      return Upload.LIST_IGNORE;
    }
    if (file.size > maxUploadBytes) {
      setUploadError('文件不能超过 5 MiB。');
      return Upload.LIST_IGNORE;
    }
    setSelectedFile(file);
    setUploadError(null);
    setPreview(null);
    setResult(null);
    setStep(1);
    return false;
  };

  async function previewFile() {
    if (!selectedFile) {
      setUploadError('请先选择 CSV 或 XLSX 文件。');
      return;
    }
    setPreviewing(true);
    setUploadError(null);
    try {
      const body = new FormData();
      body.append('file', selectedFile);
      body.append('mode', mode);
      const nextPreview = await request<ImportPreview>('/api/assets/imports/preview', { method: 'POST', body });
      setPreview(nextPreview);
      setNow(Date.now());
      setStep(2);
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '预检失败，请检查文件后重试。');
    } finally {
      setPreviewing(false);
    }
  }

  async function refreshPreview() {
    if (!preview) return;
    try {
      const nextPreview = await request<ImportPreview>(`/api/assets/imports/${preview.import_id}`);
      setPreview(nextPreview);
      setNow(Date.now());
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : '预检状态刷新失败。');
    }
  }

  async function commitImport() {
    if (!preview || !canCommit) return;
    const imported = await runAction(
      `资产导入完成：新增 ${preview.summary.create} 台，更新 ${preview.summary.update} 台。`,
      () => request<ImportCommit>(`/api/assets/imports/${preview.import_id}/commit`, { method: 'POST' }),
    );
    if (!imported) {
      await refreshPreview();
      setStep(2);
      return;
    }
    await onImported();
    setResult(imported as ImportCommit);
  }

  return (
    <div className="asset-import-wizard">
      <Steps current={currentStep} responsive size="small" items={importSteps.map((title) => ({ title }))} />

      {result ? <div className="asset-import-result">
        <Alert type="success" showIcon icon={<CheckCircle2 size={17} />} message="资产已导入" description={`本次新增 ${result.created} 台，更新 ${result.updated} 台。资产列表已刷新。`} />
        <div className="asset-import-actions"><Button type="primary" onClick={onClose}>关闭</Button></div>
      </div> : <>
        <section className="asset-import-section" aria-label="导入模板">
          <div>
            <Typography.Text strong>选择导入模式</Typography.Text>
            <Typography.Paragraph type="secondary">新增模式不接受资产 ID；更新模式必须使用模板中的资产 ID 精确定位现有资产。</Typography.Paragraph>
          </div>
          <Segmented value={mode} onChange={(value) => { setMode(value as ImportMode); setPreview(null); setStep(Math.min(step, 1)); }} options={[{ label: '新增资产', value: 'create' }, { label: '更新资产', value: 'update' }]} />
          <Space wrap>
            <Tooltip title="下载 CSV 模板"><Button icon={<Download size={16} />} loading={downloading === 'csv'} onClick={() => void downloadTemplate('csv')}>CSV 模板</Button></Tooltip>
            <Tooltip title="下载 XLSX 模板"><Button icon={<FileSpreadsheet size={16} />} loading={downloading === 'xlsx'} onClick={() => void downloadTemplate('xlsx')}>XLSX 模板</Button></Tooltip>
          </Space>
        </section>

        <section className="asset-import-section" aria-label="上传预检">
          <Alert type="info" showIcon message="上传限制：仅 CSV/XLSX，单文件不超过 5 MiB，最多 500 条非空数据行。模板不得包含密码、私钥、Token 或访问密钥。" />
          <Upload.Dragger accept=".csv,.xlsx" multiple={false} maxCount={1} showUploadList={false} beforeUpload={beforeUpload} className="asset-import-dropzone">
            <p className="ant-upload-drag-icon"><UploadCloud size={24} /></p>
            <p className="ant-upload-text">选择或拖入导入文件</p>
            <p className="ant-upload-hint">服务端将校验列名、格式、重复项、平台、节点和凭据引用。</p>
          </Upload.Dragger>
          {selectedFile ? <div className="asset-import-file"><Typography.Text ellipsis>{selectedFile.name}</Typography.Text><Typography.Text type="secondary">{(selectedFile.size / 1024).toFixed(1)} KiB</Typography.Text><Button type="link" size="small" onClick={() => { setSelectedFile(null); setPreview(null); }}>移除</Button></div> : null}
          <div className="asset-import-actions"><Button type="primary" icon={<UploadCloud size={16} />} disabled={!selectedFile} loading={previewing} onClick={() => void previewFile()}>上传并预检</Button></div>
        </section>

        {uploadError ? <Alert type="error" showIcon closable onClose={() => setUploadError(null)} message={uploadError} /> : null}

        {preview ? <section className="asset-import-section asset-import-preview" aria-label="预检结果">
          <div className="asset-import-preview-heading">
            <div><Typography.Text strong>预检结果</Typography.Text><Typography.Paragraph type="secondary">导入编号：<Typography.Text code copyable={{ text: preview.import_id }}>{preview.import_id}</Typography.Text></Typography.Paragraph></div>
            <Space wrap>
              <Tag color={preview.status === 'previewed' ? 'blue' : preview.status === 'committed' ? 'green' : preview.status === 'failed' ? 'red' : 'gold'}>{importStatusText[preview.status]}</Tag>
              <Button size="small" icon={<RefreshCcw size={14} />} onClick={() => void refreshPreview()}>刷新状态</Button>
            </Space>
          </div>
          <Alert type={canCommit ? 'success' : preview.status === 'failed' ? 'error' : 'warning'} showIcon icon={canCommit ? <CheckCircle2 size={17} /> : <Clock3 size={17} />} message={previewMessage} description={canCommit ? '全部数据通过预检，可进入确认导入。' : preview.summary.invalid ? `发现 ${preview.summary.invalid} 条错误，请修正源文件后重新上传预检。` : '预检不可提交，请刷新状态或重新上传。'} />
          <Descriptions size="small" bordered column={{ xs: 2, sm: 3, md: 6 }} className="asset-import-summary">
            <Descriptions.Item label="总计">{preview.summary.total}</Descriptions.Item>
            <Descriptions.Item label="有效"><Typography.Text type="success">{preview.summary.valid}</Typography.Text></Descriptions.Item>
            <Descriptions.Item label="错误"><Typography.Text type={preview.summary.invalid ? 'danger' : undefined}>{preview.summary.invalid}</Typography.Text></Descriptions.Item>
            <Descriptions.Item label="新增">{preview.summary.create}</Descriptions.Item>
            <Descriptions.Item label="更新">{preview.summary.update}</Descriptions.Item>
            <Descriptions.Item label="模式">{preview.mode === 'create' ? '新增' : '更新'}</Descriptions.Item>
          </Descriptions>
          <div className="asset-import-table">
            <Table<ImportRow> rowKey="row_number" size="small" pagination={{ size: 'small', pageSize: 20, showSizeChanger: false, showTotal: (total) => `共 ${total} 行` }} scroll={{ x: 1100 }} dataSource={preview.rows} columns={[
              { title: '行号', dataIndex: 'row_number', width: 72 },
              { title: '操作', dataIndex: 'action', width: 82, render: (value: ImportMode) => value === 'create' ? '新增' : '更新' },
              { title: '状态', dataIndex: 'status', width: 90, render: (value: ImportRow['status']) => <Tag color={value === 'valid' ? 'green' : 'red'}>{value === 'valid' ? '通过' : '错误'}</Tag> },
              { title: '错误信息', dataIndex: 'errors', width: 260, render: (errors: string[]) => errors.length ? <Typography.Text type="danger">{errors.join('；')}</Typography.Text> : '-' },
              { title: '名称', dataIndex: ['asset', 'hostname'], width: 140 },
              { title: '地址', dataIndex: ['asset', 'ip'], width: 140 },
              { title: '端口', dataIndex: ['asset', 'ssh_port'], width: 76, render: (value: number | null) => value ?? '-' },
              { title: '平台 ID', dataIndex: ['asset', 'platform_id'], width: 132 },
              { title: '节点路径', dataIndex: ['asset', 'node_path'], width: 160 },
              { title: '系统', dataIndex: ['asset', 'os_type'], width: 110 },
              { title: '标签', dataIndex: ['asset', 'tags'], width: 160, render: (tags: string[]) => tags.join('，') || '-' },
              { title: '资产 ID', dataIndex: ['asset', 'asset_id'], width: 150, render: (value: string) => value || '-' },
              { title: '凭据 ID', dataIndex: ['asset', 'credential_id'], width: 150, render: (value: string) => value || '-' },
            ]} />
          </div>
          <div className="asset-import-actions">
            <Button onClick={() => setStep(1)}>重新上传</Button>
            <Button type="primary" disabled={!canCommit} onClick={() => setStep(3)}>进入确认导入</Button>
          </div>
        </section> : null}

        {preview && step === 3 ? <section className="asset-import-section asset-import-confirm" aria-label="确认导入">
          <Alert type="warning" showIcon message="确认后将一次性写入全部通过预检的资产。提交前会再次校验平台、节点、凭据和资产额度。" />
          <div className="asset-import-actions"><Button onClick={() => setStep(2)}>返回预检</Button><Button type="primary" disabled={!canCommit} loading={working} onClick={() => void commitImport()}>确认导入</Button></div>
        </section> : null}
      </>}
    </div>
  );
}
