import { useState, useEffect, useRef, useCallback } from 'react';
import { useMountEffect } from './useMountEffect';
import type { WSUpdate, WSRealtimeUpdate, WSRealtimeGlobal } from '../lib/types';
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
  const [lastEvent, setLastEvent] = useState<WSRealtimeUpdate | WSRealtimeGlobal | null>(null);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number>(0);
  const userRef = useRef<string | null | undefined>(user);
  const reconnectTimerRef = useRef<number | null>(null);
  const shouldReconnectRef = useRef(true);
  // Latest snapshot in a ref so the realtime merge can read it without
  // re-binding ws.onmessage on every state change.
  const dataRef = useRef<WSUpdate | null>(null);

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
            const next = msg as WSUpdate;
            dataRef.current = next;
            setData(next);
          } else if (msg.type === 'realtime_update') {
            // Event-driven fast path. Overlay user-scoped fields onto the
            // last snapshot; spot/hedge/funding/halt stay from the snapshot.
            // Until the first snapshot arrives we drop these — the next 1s
            // tick will deliver consistent state moments later.
            const evt = msg as WSRealtimeUpdate;
            const base = dataRef.current;
            if (base && (!userRef.current || evt.user === userRef.current)) {
              const merged: WSUpdate = {
                ...base,
                timestamp: evt.timestamp ?? base.timestamp,
                positions: evt.positions,
                orders: evt.orders,
                portfolio_greeks: evt.portfolio_greeks,
                balance: evt.balance,
              };
              dataRef.current = merged;
              setData(merged);
            }
            setLastEvent(evt);
          } else if (msg.type === 'realtime_global') {
            setLastEvent(msg as WSRealtimeGlobal);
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

  return { data, connected, lastEvent };
}
