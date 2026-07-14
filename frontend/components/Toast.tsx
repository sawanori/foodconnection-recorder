'use client';

import { useEffect, useState } from 'react';
import type { Toast } from '@/hooks/useToast';

const TOAST_DURATION = 5000;

const typeStyles: Record<Toast['type'], { bg: string; border: string; text: string; icon: string }> = {
  success: {
    bg: 'bg-green-50',
    border: 'border-green-400',
    text: 'text-green-800',
    icon: 'text-green-500',
  },
  error: {
    bg: 'bg-red-50',
    border: 'border-red-400',
    text: 'text-red-800',
    icon: 'text-red-500',
  },
  warning: {
    bg: 'bg-yellow-50',
    border: 'border-yellow-400',
    text: 'text-yellow-800',
    icon: 'text-yellow-500',
  },
  info: {
    bg: 'bg-blue-50',
    border: 'border-blue-400',
    text: 'text-blue-800',
    icon: 'text-blue-500',
  },
};

const typeIcons: Record<Toast['type'], string> = {
  success: '\u2713', // checkmark
  error: '\u2717',   // cross
  warning: '\u26A0', // warning triangle
  info: '\u2139',    // info circle
};

function ToastItem({
  toast,
  onDismiss,
}: {
  toast: Toast;
  onDismiss: (id: string) => void;
}) {
  const [isVisible, setIsVisible] = useState(false);
  const [isLeaving, setIsLeaving] = useState(false);

  useEffect(() => {
    // Trigger enter animation
    const enterTimer = requestAnimationFrame(() => {
      setIsVisible(true);
    });

    // Auto-dismiss
    const dismissTimer = setTimeout(() => {
      setIsLeaving(true);
      setTimeout(() => onDismiss(toast.id), 300);
    }, TOAST_DURATION);

    return () => {
      cancelAnimationFrame(enterTimer);
      clearTimeout(dismissTimer);
    };
  }, [toast.id, onDismiss]);

  const handleDismiss = () => {
    setIsLeaving(true);
    setTimeout(() => onDismiss(toast.id), 300);
  };

  const styles = typeStyles[toast.type];

  return (
    <div
      className={`
        flex items-start gap-3 w-80 p-4 rounded-lg border shadow-lg
        ${styles.bg} ${styles.border}
        transition-all duration-300 ease-in-out
        ${isVisible && !isLeaving ? 'opacity-100 translate-x-0' : 'opacity-0 translate-x-4'}
      `}
      role="alert"
    >
      <span className={`text-lg font-bold flex-shrink-0 ${styles.icon}`}>
        {typeIcons[toast.type]}
      </span>
      <p className={`text-sm flex-1 ${styles.text}`}>{toast.message}</p>
      <button
        onClick={handleDismiss}
        className={`flex-shrink-0 text-sm font-medium hover:opacity-70 ${styles.text}`}
        aria-label="閉じる"
      >
        &times;
      </button>
    </div>
  );
}

export function ToastContainer({
  toasts,
  onDismiss,
}: {
  toasts: Toast[];
  onDismiss: (id: string) => void;
}) {
  if (toasts.length === 0) return null;

  return (
    <div className="fixed top-4 right-4 z-50 flex flex-col gap-2">
      {toasts.map((toast) => (
        <ToastItem key={toast.id} toast={toast} onDismiss={onDismiss} />
      ))}
    </div>
  );
}
