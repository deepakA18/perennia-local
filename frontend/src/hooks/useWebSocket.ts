import { useState, useEffect, useRef, useCallback } from 'react';
import { useMountEffect } from './useMountEffect';
import type { WSUpdate } from '../lib/types';
import { getAuthToken } from '../lib/api';

const WS_URL = (() => {
  const wsFromEnv = (import.meta.env.VITE_WS_URL ?? '').trim();
  if (wsFromEnv) return wsFromEnv;

  const apiFromEnv = (import.meta.env.VITE_API_URL ?? '').trim();
  if (apiFromEnv) {
    const base = apiFromEnv.replace(/\/+$/, '').replace(/\/api$/, '');
    return `${base.replace(/^http/i, 'ws')}/ws`;
  }

  return (window.location.protocol === 'https:' ? 'wss://' : 'ws://') + window.location.host + '/ws';
})();

export function useWebSocket(user?: string | null) {
  const [data, setData] = useState<WSUpdate | null>(null);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number>(0);
  const userRef = useRef<string | null | undefined>(user);
  const reconnectTimerRef = useRef<number | null>(null);
  const shouldReconnectRef = useRef(true);

  const sendSubscription = useCallback(async (ws: WebSocket, nextUser: string | null | undefined) => {
    if (ws.readyState !== WebSocket.OPEN) return;
    const token = await getAuthToken();
    ws.send(JSON.stringify({ type: 'subscribe', user: nextUser ?? undefined, token: token ?? undefined }));
  }, []);

  const connect = useCallback(() => {
    try {
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => {
        setConnected(true);
        reconnectRef.current = 0;
        void sendSubscription(ws, userRef.current);
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'update') {
            setData(msg as WSUpdate);
          }
        } catch {}
      };

      ws.onclose = () => {
        setConnected(false);
        if (!shouldReconnectRef.current) return;
        const delay = Math.min(1000 * Math.pow(2, reconnectRef.current), 30000);
        reconnectRef.current++;
        reconnectTimerRef.current = window.setTimeout(connect, delay);
      };

      ws.onerror = () => ws.close();
    } catch {}
  }, [sendSubscription]);

  useEffect(() => {
    userRef.current = user;
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    void sendSubscription(ws, user);
  }, [user, sendSubscription]);

  /* Rule 4: mount-once WS connection setup */
  useMountEffect(() => {
    shouldReconnectRef.current = true;
    connect();
    return () => {
      shouldReconnectRef.current = false;
      if (reconnectTimerRef.current != null) {
        window.clearTimeout(reconnectTimerRef.current);
      }
      if (wsRef.current) {
        wsRef.current.onclose = null;
        wsRef.current.onerror = null;
      }
      wsRef.current?.close();
    };
  });

  return { data, connected };
}
