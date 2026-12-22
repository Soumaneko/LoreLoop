const PROVIDER_MESSAGES = {
  auth_failed: {
    title: "API Key 无效",
    message: "API Key 无效或没有访问权限。",
    guidance: "请前往【模型服务】更新密钥。",
  },
  permission_denied: {
    title: "模型访问受限",
    message: "当前账号无权访问该模型。",
    guidance: "请前往【模型服务】检查配置或更换模型。",
  },
  model_not_found: {
    title: "模型不存在",
    message: "指定模型不存在。",
    guidance: "请前往【模型服务】核对模型名称。",
  },
  thinking_unsupported: {
    title: "模型不支持深度思考",
    message: "当前模型不支持所选思考模式。",
    guidance: "请在游玩设置中关闭「正文深度思考」，或切换模型。",
  },
  rate_limited: {
    title: "请求过于频繁",
    message: "触发服务商频率限制。",
    guidance: "请稍后重试，或检查服务配额。",
  },
  endpoint_unreachable: {
    title: "无法连接服务",
    message: "无法连接服务地址，请检查地址和网络。",
    guidance: "如使用代理或本地模型服务，也请核对相应配置。",
  },
  provider_error: {
    title: "模型服务异常",
    message: null,
  },
};

export function playerErrorFeedback(
  error,
  fallback = "操作未能完成，请稍后重试。",
  { pendingPreserved = false, confirmationOutcome = null } = {},
) {
  const code = error?.code;
  const preset = PROVIDER_MESSAGES[code];
  let providerMessage;
  if (preset) {
    const cause = error?.message || preset.message || fallback;
    providerMessage = preset.guidance && !cause.includes(preset.guidance)
      ? `${cause}\n${preset.guidance}` : cause;
  }
  if (confirmationOutcome) {
    const statuses = {
      confirmed: ["本回合已保存，部分收尾未完成", "正文已写入存档，请刷新界面读取最新状态。"],
      not_confirmed: ["本回合尚未保存", "可重新点击【确认本回合】，或改用【重构回合】。"],
      in_progress: ["仍在保存中", "请稍候片刻，暂勿重复操作。"],
      unknown: ["保存状态未明", "连接中断，请先点击【检查保存状态】，暂勿重复提交。"],
    };
    const [title, status] = statuses[confirmationOutcome] || statuses.unknown;
    return { title, message: `${providerMessage || error?.message || "操作未正常结束。"}\n${status}` };
  }

  if (code === "validation_error") {
    return {
      title: "操作未能完成",
      message: error?.message || "请检查填写内容后重试。",
    };
  }
  if (code === "timeout") {
    const base = error?.message || "等待响应超时，请稍后重试。";
    if (pendingPreserved) {
      return {
        title: "请求超时",
        message: `${base}\n当前正文已保留。`,
      };
    }
    return {
      title: "请求超时",
      message: base,
    };
  }
  if (preset) {
    return {
      title: preset.title,
      message: providerMessage,
      action: "openModelConfig",
    };
  }
  if (code === "connection_failed" || code === "request_timeout") {
    return {
      title: "连接出现问题",
      message: error?.message || "请检查本地服务或模型连接后重试。",
    };
  }
  if (pendingPreserved) {
    return {
      title: "操作未能完成",
      message: `${error?.message || fallback}\n当前正文已保留。`,
    };
  }
  return {
    title: "操作未能完成",
    message: error?.message || fallback,
  };
}
