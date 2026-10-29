@echo off
chcp 65001 >nul
title BookSync - 装 GPU 版 OCR
cd /d "%~dp0"

echo ============================================
echo   把 CPU 版 paddle 换成 GPU 版
echo   （需要 NVIDIA 显卡 + 已装显卡驱动）
echo ============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [错误] 还没建环境，先双击 setup.bat。
    pause
    exit /b 1
)

set "PY=.venv\Scripts\python.exe"

echo [1/4] 卸载 CPU 版 paddle ...
"%PY%" -m pip uninstall -y paddlepaddle paddlepaddle-gpu >nul 2>&1

echo [2/4] 装 GPU 版 paddle（cu126，约 700MB，慢）...
"%PY%" -m pip install paddlepaddle-gpu==3.3.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
if errorlevel 1 (
    echo.
    echo [错误] 装不上。可能是显卡驱动太旧，或网络到 paddle 源不通。
    echo        先用 CPU 版也能跑，只是慢。
    pause
    exit /b 1
)

echo.
echo [3/4] 补依赖（--no-deps 装完必须补，否则 import 就崩）...
"%PY%" -m pip install protobuf httpx "opt-einsum==3.3.0" "safetensors>=0.6.0" networkx

echo.
echo [4/4] 补 CUDA 运行时 DLL（不装会报 cudnn64_9.dll error 126）...
"%PY%" -m pip install "nvidia-cudnn-cu12==9.5.1.17" "nvidia-cublas-cu12==12.6.4.1" "nvidia-cuda-runtime-cu12==12.6.77" "nvidia-cufft-cu12==11.3.0.4" "nvidia-curand-cu12==10.3.7.77" "nvidia-cusolver-cu12==11.7.1.2" "nvidia-cusparse-cu12==12.5.4.2"

echo.
echo 检查：
"%PY%" -c "import paddle; print('paddle', paddle.__version__); print('compiled_with_cuda =', paddle.is_compiled_with_cuda()); print('gpu 数 =', paddle.device.cuda.device_count())"

echo.
echo ============================================
echo   如果上面 compiled_with_cuda 是 True，就成功了。
echo   然后启动：python main.py
echo ============================================
pause
