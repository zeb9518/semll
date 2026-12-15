"use client";

import { toast } from "@heroui/react";
import { useEffect } from "react";
import { errorMessage } from "./api";

interface NoticeScope {
  id?: string;
  lastError?: string;
}

const scopes = new Map<string, NoticeScope>();

function scopeState(scope: string): NoticeScope {
  let state = scopes.get(scope);
  if (!state) {
    state = {};
    scopes.set(scope, state);
  }
  return state;
}

function show(scope: string, title: string, description: string | undefined, failure: boolean) {
  const state = scopeState(scope);
  const options = {
    description: description ?? null,
    variant: failure ? ("danger" as const) : ("default" as const),
    indicator: failure ? undefined : null,
    timeout: failure ? 7000 : 3000,
  };
  state.id = state.id ? toast.update(state.id, title, options) : toast(title, options);
}

export function noticeRecovered(scope: string) {
  const state = scopes.get(scope);
  if (state) state.lastError = undefined;
}

export function noticeSuccess(scope: string, title: string, description?: string) {
  noticeRecovered(scope);
  show(scope, title, description, false);
}

export function noticeError(scope: string, cause: unknown, title = "操作失败", background = false) {
  const message = errorMessage(cause);
  const fingerprint = `${title}:${message}`;
  const state = scopeState(scope);
  if (background && state.lastError === fingerprint) return;
  state.lastError = fingerprint;
  show(scope, title, message, true);
}

interface QueryResult {
  isError: boolean;
  isSuccess: boolean;
  error: unknown;
}

/** A retry starting is not recovery. Only a successful query resets background deduplication. */
export function useQueryErrorNotice(scope: string, query: QueryResult, title: string) {
  useEffect(() => {
    if (query.isError) noticeError(scope, query.error, title, true);
    else if (query.isSuccess) noticeRecovered(scope);
  }, [scope, query.isError, query.isSuccess, query.error, title]);
}

export async function queryActionNotice(
  scope: string,
  operation: () => Promise<QueryResult>,
  success: string,
  failure: string,
) {
  try {
    const result = await operation();
    if (result.isError) noticeError(scope, result.error, failure);
    else if (result.isSuccess) noticeSuccess(scope, success);
  } catch (cause) {
    noticeError(scope, cause, failure);
  }
}
