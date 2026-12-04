from langfuse import Langfuse

from untils.env_utils import LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_BASE_URL


def test_langfuse_trace():
    langfuse = Langfuse(
        public_key=LANGFUSE_PUBLIC_KEY,
        secret_key=LANGFUSE_SECRET_KEY,
        base_url=LANGFUSE_BASE_URL,
    )
    with langfuse.start_as_current_observation(
        as_type="span",
        name="finagent_sdk_test",
        input={"message":"Hello Langfuse"}
    ) as span:
        span.update(
            output={"result":"SDK trace test successful"}
        )

    #确保测试程序退出前发送缓冲的数据
    langfuse.flush()

    print("Trace 已提交")

if __name__ == "__main__":
    test_langfuse_trace()