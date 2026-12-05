from langfuse.langchain import CallbackHandler

from observability.langfuse_client import get_langfuse
from untils.log_utils import log

"""
每个Http请求创建一个新的CallbackHandler,而不是将Handler做成全局单例
原因是我们希望每次/chat,/approval都有独立的上下文追踪
Langfuse Client仍然是进程级共享的；Handler则是请求级的
"""
def create_langfuse_handler() -> CallbackHandler | None:
    """
    创建请求级 LangFuse CallbackHandler

    Langfuse 未启用或创建失败返回None,
    不影响Agent正常执行
    """

    try:
        client = get_langfuse()

        if client is None:
            return None
        #内部：callbackHandler里调用get_client()
        return CallbackHandler()

    except Exception as e:
        log.warning(
            f"Langfuse CallbackHandler创建失败，跳过本次追踪:{e}"
        )
        return None