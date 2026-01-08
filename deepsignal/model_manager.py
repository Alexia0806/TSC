"""
LM Studio模型管理器
用于在显存有限的情况下依次加载、预热模型
通过HTTP API触发LM Studio的JIT加载，配合LM Studio的自动内存管理
"""
from __future__ import annotations

import time
import requests
from loguru import logger


class LMStudioModelManager:
    """管理LM Studio模型的加载和预热（通过HTTP API）"""
    
    def __init__(self, base_url: str):
        """
        初始化模型管理器
        
        Args:
            base_url: LM Studio的API地址，例如 "http://host.docker.internal:1234/v1"
        """
        self.base_url = base_url.rstrip("/")
        self.currently_loaded_model: str | None = None
        
        logger.info(f"LM Studio模型管理器初始化: base_url={self.base_url}")
        logger.info("提示: 建议在LM Studio设置中启用'自动卸载未使用的模型'以管理显存")
        
    def is_model_loaded(self, model_id: str) -> bool:
        """
        检查模型是否已加载
        
        Args:
            model_id: 模型ID
            
        Returns:
            True如果模型已加载，否则False
        """
        try:
            url = f"{self.base_url}/models"
            response = requests.get(url, timeout=5)
            if response.status_code == 200:
                data = response.json()
                models = data.get("data", [])
                for model in models:
                    if model.get("id") == model_id:
                        return True
            return False
        except Exception as exc:
            logger.debug(f"检查模型加载状态失败: {exc}")
            return False
    
    def prepare_model(self, model_id: str) -> bool:
        """
        准备模型（标记为当前模型，实际加载通过JIT）
        
        Args:
            model_id: 模型ID
            
        Returns:
            True（总是成功，实际加载由LM Studio的JIT机制处理）
        """
        logger.info(f"准备模型: {model_id} (将通过首次请求触发JIT加载)")
        self.currently_loaded_model = model_id
        return True
    
    def warmup_model(
        self, 
        model_id: str, 
        max_wait_seconds: float = 60.0,
        check_interval: float = 2.0
    ) -> bool:
        """
        预热模型，发送测试请求并等待模型就绪
        
        Args:
            model_id: 模型ID
            max_wait_seconds: 最大等待时间（秒），默认60秒
            check_interval: 检查间隔（秒），默认2秒
            
        Returns:
            True如果预热成功，否则False
        """
        logger.info(f"正在预热模型: {model_id} (最多等待 {max_wait_seconds:.0f} 秒)")
        
        # 发送warmup请求到LM Studio
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": "你是一个AI助手。"},
                {"role": "user", "content": "你好"}
            ],
            "temperature": 0.0,
            "max_tokens": 10,
        }
        
        start_time = time.time()
        attempt = 0
        
        while time.time() - start_time < max_wait_seconds:
            attempt += 1
            elapsed = time.time() - start_time
            
            try:
                remaining = max_wait_seconds - elapsed
                timeout = max(10.0, min(30.0, remaining))
                
                logger.info(f"发送warmup请求 (尝试 {attempt}, 已等待 {elapsed:.1f}/{max_wait_seconds:.0f} 秒)...")
                
                response = requests.post(
                    url, 
                    json=payload, 
                    timeout=timeout
                )
                
                if response.status_code == 200:
                    data = response.json()
                    # 检查是否有有效响应
                    if data.get("choices") and len(data["choices"]) > 0:
                        total_time = time.time() - start_time
                        logger.info(f"✓ 模型 {model_id} 预热成功，耗时 {total_time:.1f} 秒")
                        return True
                else:
                    logger.warning(f"Warmup请求返回状态码 {response.status_code}，2秒后重试...")
                    
            except requests.exceptions.Timeout:
                logger.warning(f"Warmup请求超时，2秒后重试...")
            except Exception as exc:
                logger.warning(f"Warmup请求失败 ({exc})，2秒后重试...")
            
            # 检查是否还有时间重试
            if time.time() - start_time < max_wait_seconds - 2:
                time.sleep(check_interval)
            else:
                break
        
        # 超时
        logger.error(f"✗ 模型 {model_id} 预热超时（{max_wait_seconds:.0f}秒）")
        logger.error(f"请检查: 1) LM Studio是否运行 2) 模型ID是否正确 3) 显存是否足够")
        return False
    
    def finish_model(self, model_id: str) -> bool:
        """
        标记模型使用完成
        实际卸载由LM Studio的自动内存管理处理
        
        Args:
            model_id: 模型ID
            
        Returns:
            True（总是成功）
        """
        logger.info(f"模型 {model_id} 评估完成，由LM Studio自动管理内存")
        logger.info("提示: 如需立即释放显存，请在LM Studio中手动卸载模型")
        
        if self.currently_loaded_model == model_id:
            self.currently_loaded_model = None
        
        return True
    
    def prepare_and_warmup(
        self, 
        model_id: str,
        warmup_max_wait: float = 60.0
    ) -> bool:
        """
        准备并预热模型（便捷方法）
        
        Args:
            model_id: 模型ID
            warmup_max_wait: 预热最大等待时间
            
        Returns:
            True如果预热成功，否则False
        """
        # 标记准备
        self.prepare_model(model_id)
        
        # 预热（触发JIT加载）
        return self.warmup_model(model_id, warmup_max_wait)

