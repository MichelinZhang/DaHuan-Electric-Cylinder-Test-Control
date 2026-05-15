import { useEffect, useRef, useCallback } from 'react';
import { wsUrl } from '../api';

export function useWebSocket({ enabled = true, onMessage, onConnect, onDisconnect }) {
  const wsRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const heartbeatRef = useRef(null);
  const reconnectAttemptsRef = useRef(0);

  const getReconnectDelay = useCallback(() => {
    const base = 1000;
    const maxDelay = 30000;
    const delay = Math.min(base * Math.pow(1.5, reconnectAttemptsRef.current), maxDelay);
    return delay + Math.random() * 500;
  }, []);

  useEffect(() => {
    if (!enabled) {
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      return;
    }

    let disposed = false;

    const connect = () => {
      if (disposed) return;

      const socket = new WebSocket(wsUrl('/ws'));
      wsRef.current = socket;

      socket.onopen = () => {
        reconnectAttemptsRef.current = 0;
        heartbeatRef.current = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send('ping');
          }
        }, 5000);
        onConnect?.();
      };

      socket.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          onMessage?.(msg.type, msg.payload);
        } catch {
          // ignore non-JSON messages
        }
      };

      socket.onerror = () => {};

      socket.onclose = () => {
        if (heartbeatRef.current) {
          clearInterval(heartbeatRef.current);
          heartbeatRef.current = null;
        }
        onDisconnect?.();
        if (!disposed) {
          reconnectAttemptsRef.current++;
          const delay = getReconnectDelay();
          reconnectTimerRef.current = setTimeout(connect, delay);
        }
      };
    };

    connect();

    return () => {
      disposed = true;
      if (heartbeatRef.current) clearInterval(heartbeatRef.current);
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [enabled, onMessage, onConnect, onDisconnect, getReconnectDelay]);

  return wsRef;
}
