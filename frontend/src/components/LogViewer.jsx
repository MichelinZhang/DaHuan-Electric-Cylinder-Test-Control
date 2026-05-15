import React, { useRef, useEffect } from 'react';
import { COLORS } from '../constants';

export function LogViewer({ logs = [], maxHeight = '200px' }) {
  const logEndRef = useRef(null);

  useEffect(() => {
    logEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [logs.length]);

  return (
    <div
      className="rounded-xl p-3 font-mono text-xs overflow-y-auto"
      style={{
        background: COLORS.panelBg,
        border: `1px solid ${COLORS.border}`,
        maxHeight,
      }}
    >
      {logs.map((line, i) => (
        <div
          key={i}
          className={`py-0.5 ${
            line.includes('[ALARM]')
              ? 'text-red-400'
              : line.includes('[NET]')
              ? 'text-blue-400'
              : line.includes('[MANUAL]')
              ? 'text-yellow-400'
              : 'text-white/60'
          }`}
        >
          {line}
        </div>
      ))}
      <div ref={logEndRef} />
    </div>
  );
}
