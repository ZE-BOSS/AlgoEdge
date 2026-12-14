import { GREEN, RED, muted } from './common';

export function Check1({ c }) {
  const color = c.ok === true ? GREEN : c.ok === false ? RED : '#94a3b8';
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, padding: '3px 0' }}>
      <span style={{ color, fontWeight: 700, width: 14 }}>{c.ok === true ? '✓' : c.ok === false ? '✗' : '·'}</span>
      <span><b>{c.rule}</b> <span style={muted}>— {c.detail}</span></span>
    </div>
  );
}

export function Card({ title, icon: Icon, right, children, style }) {
  return (
    <div className="card" style={{ marginBottom: 16, ...style }}>
      {(title || right) && (
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 10, flexWrap: 'wrap' }}>
          <h3 className="card-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>{Icon && <Icon size={16} />}{title}</h3>
          {right}
        </div>
      )}
      {children}
    </div>
  );
}
