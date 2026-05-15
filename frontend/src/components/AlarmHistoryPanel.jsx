import React from 'react';
import { motion } from 'framer-motion';

export function AlarmHistoryPanel({ alarmHistory = [], onClear }) {
  return (
    <motion.div
      key="alarms"
      initial={{ opacity: 0, scale: 0.95 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: 0.95 }}
      transition={{ duration: 0.3 }}
      className="flex flex-col gap-4 h-full min-h-0 overflow-auto"
    >
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-white">Alarm History</h2>
        <button
          onClick={onClear}
          className="px-3 py-1 text-xs rounded bg-red-600/20 text-red-400 hover:bg-red-600/40 transition-colors"
        >
          Clear
        </button>
      </div>
      {alarmHistory.length === 0 ? (
        <div className="text-white/40 text-sm text-center py-8">No alarms recorded.</div>
      ) : (
        <div className="space-y-2 overflow-auto max-h-[calc(100vh-200px)]">
          {alarmHistory.map((alarm, idx) => (
            <div
              key={idx}
              className={`p-3 rounded-lg border ${
                alarm.severity === 'hard'
                  ? 'border-red-500/40 bg-red-500/10'
                  : 'border-yellow-500/40 bg-yellow-500/10'
              }`}
            >
              <div className="flex items-center justify-between text-xs">
                <span
                  className={`font-mono ${
                    alarm.severity === 'hard' ? 'text-red-400' : 'text-yellow-400'
                  }`}
                >
                  {alarm.code} | Axis {alarm.axis}{' '}
                  {alarm.group ? `(${alarm.group})` : ''}
                </span>
                <span className="text-white/40">
                  {new Date(alarm.timestamp).toLocaleTimeString()}
                </span>
              </div>
              <div className="text-sm text-white/80 mt-1">{alarm.message}</div>
              {alarm.description && (
                <div className="text-xs text-white/50 mt-1">{alarm.description}</div>
              )}
            </div>
          ))}
        </div>
      )}
    </motion.div>
  );
}
