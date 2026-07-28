import React from 'react';
import { Button, Progress, Space, Typography } from 'antd';

export type MetricTone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger';

type CommandHeroProps = {
  successRate: number;
  focusCount: number;
  assetPercent: number;
  assetTotal: number;
  assetLimit: number;
  onOpenIncidents: () => void;
  onOpenApprovals: () => void;
  onOpenCollection: () => void;
};

type MetricCardProps = {
  title: string;
  value: React.ReactNode;
  suffix?: React.ReactNode;
  hint: React.ReactNode;
  tone?: MetricTone;
  loading?: boolean;
  onClick?: () => void;
};

export function CommandHero({
  successRate,
  focusCount,
  assetPercent,
  assetTotal,
  assetLimit,
  onOpenIncidents,
  onOpenApprovals,
  onOpenCollection,
}: CommandHeroProps) {
  return (
    <section className="ops-hero">
      <div className="ops-hero-main">
        <Typography.Text className="hero-kicker">SmartOps 本地中心</Typography.Text>
        <Typography.Title level={2}>运维指挥台</Typography.Title>
        <Typography.Paragraph>
          采集、检测、AI 分析、审批、执行、验证一屏掌控，面向客户交付的本地运维闭环。
        </Typography.Paragraph>
        <Space wrap>
          <Button type="primary" onClick={onOpenIncidents}>处理事件</Button>
          <Button onClick={onOpenApprovals}>工单审批</Button>
          <Button onClick={onOpenCollection}>运行采集</Button>
        </Space>
      </div>
      <div className="ops-hero-side">
        <div className="hero-status-row">
          <span>闭环效率</span>
          <strong>{successRate}%</strong>
          <small>执行成功率</small>
        </div>
        <div className="hero-status-row">
          <span>安全边界</span>
          <strong>R1</strong>
          <small>人工审批 / Playbook 执行</small>
        </div>
        <div className={`hero-status-row ${focusCount > 0 ? 'is-attention' : 'is-calm'}`}>
          <span>今日重点</span>
          <strong>{focusCount}</strong>
          <small>高危、待审批、失败执行</small>
        </div>
        <div className="hero-status-row">
          <span>资产额度</span>
          <Progress percent={assetPercent} size="small" showInfo={false} />
          <small>{assetTotal} / {assetLimit || '-'} 台</small>
        </div>
      </div>
    </section>
  );
}

export function MetricCard({ title, value, suffix, hint, tone = 'neutral', loading, onClick }: MetricCardProps) {
  const content = (
    <>
      <span className="metric-label">{title}</span>
      <strong className="metric-value">
        {loading ? '读取中' : value}
        {suffix ? <small>{suffix}</small> : null}
      </strong>
      <span className="metric-hint">{hint}</span>
    </>
  );
  const className = `metric-card tone-${tone}${onClick ? ' is-clickable' : ''}`;
  if (onClick) {
    return <button type="button" className={`${className} as-button`} onClick={onClick} disabled={loading}>{content}</button>;
  }
  return <div className={className} aria-busy={loading}>{content}</div>;
}
