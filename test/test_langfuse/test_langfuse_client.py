
from langfuse import get_client
from dotenv import load_dotenv
load_dotenv(override=True)

def test_langfuse_auth():
    """验证 Langfuse SDK 初始化和 API Key 认证"""

    langfuse = get_client()

    # 验证是否成功连接 Langfuse
    result = langfuse.auth_check()

    assert result is True

    print("Langfuse SDK 初始化成功")
    print("Langfuse 身份认证成功")


if __name__ == "__main__":
    test_langfuse_auth()
