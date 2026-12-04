"""管理langfuse_client的创建和获取"""
from langfuse import Langfuse,get_client

from untils.env_utils import LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_BASE_URL
from untils.log_utils import log
#当前进程使用的Langfuse Client
_client:Langfuse | None = None

#是否已经执行过初始化
_initialized = False

def init_langfuse() -> Langfuse | None:
    """
    初始化Langfuse Client

    返回：
        Langfuse:初始化成功
        None:未配置或初始化失败
    """
    global _client, _initialized

    #防止重复初始化
    if _initialized:
        return _client

    #检查必要配置
    if not all([LANGFUSE_PUBLIC_KEY,
        LANGFUSE_SECRET_KEY,
        LANGFUSE_BASE_URL,]):
        log.warning("Langfuse配置不完整，观测功能已禁用")
        return None

    try:
        #使用SDK自带的客户端管理机制
        _client = get_client(public_key=LANGFUSE_PUBLIC_KEY)
        _initialized = True
        log.info("Langfuse Client初始化成功")
        return _client
    except Exception as e:
        _client = None
        log.exception(f"Langfuse Client初始化失败，观测功能降级运行：{e}")
        return None

def get_langfuse() -> Langfuse | None:
    """
    获取已经初始化的Langfuse Client
    """
    if not _initialized:
        raise RuntimeError(
            "Langfuse尚未初始化，请先调用 init_langfuse()"
        )
    return _client
def shutdown_langfuse() -> None:
    """
    关闭 Langfuse Client,刷新缓冲数据并释放关闭后台资源
    """
    global _client, _initialized
    if _client is None:
        _initialized = False
        return
    try:
        #把内存里还没有发出去的所有埋点数据，立刻阻塞等待全部提交给Langfuse后端，同时它比单纯flush()多一步：关闭上报后台线程，销毁客户端
        _client.shutdown()
        log.info("Langfuse Client已关闭")
    except Exception as e:
        log.exception(f"Langfuse Client 关闭失败：{e}")

    finally:
        _client = None
        _initialized = False


