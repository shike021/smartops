const UTC_TIMESTAMP_SUFFIX = /(?:Z|[+-]\d{2}:\d{2})$/i;

function normalizeTimestamp(value: string) {
  const normalized = value.trim().replace(' ', 'T');
  if (!normalized.includes('T') || UTC_TIMESTAMP_SUFFIX.test(normalized)) return normalized;
  return `${normalized}Z`;
}

export function formatChinaTime(value?: string | null) {
  if (!value) return '-';
  const date = new Date(normalizeTimestamp(value));
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
}
