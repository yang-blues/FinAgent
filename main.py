from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from api.routes import router
from fin_mcp_server.market_mcp import get_stock_tools
from observability.langfuse_client import init_langfuse, shutdown_langfuse
from untils.env_utils import POSTGRES_URI
from untils.log_utils import log

#异步上下文装饰器,yield前对应资源初始化，之后一般放finally资源关闭释放和清理，适用于有执行生命周期的管理
@asynccontextmanager
async def lifespan(app:FastAPI):
    #1.初始化Langfuse(失败不影响业务启动)
    init_langfuse()
    try:
        # 2. 获取 MCP 行情工具
        try:
            stock_tools = await get_stock_tools()
        except Exception as e:
            log.warning(f"行情 MCP 不可用，行情助理降级为仅本地工具: {e}")
            stock_tools = []
        #3.创建postgreSQL的异步连接
        async with AsyncPostgresSaver.from_conn_string(POSTGRES_URI) as checkpointer:

            #4.初始化Checkpointer所需的数据表
            # await checkpointer.setup()
            #5.延迟导入，构建并编译Langgraph
            from graph_fin.graph_build import build_graph

            builder = build_graph(stock_tools=stock_tools,checkpointer=checkpointer)
            graph = builder.compile(checkpointer=checkpointer)

            #6.将编译后的图保存到FastAPI应用状态中
            app.state.graph = graph
            log.info("Langgraph初始化成功")

            yield
    finally:
        #7.关闭Langfuse
        shutdown_langfuse()
        log.info("Langfuse资源已释放")
        # 释放 async 数据层连接池（SQLAlchemy async engine）
        from untils.async_db import close_async_engine
        await close_async_engine()
        log.info("Langgraph资源已释放")
app = FastAPI(lifespan=lifespan)

app.include_router(router)
@app.get("/")
async def root():
    return {"message": "FastAPI 服务运行成功"}
