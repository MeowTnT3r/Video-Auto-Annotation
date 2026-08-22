import argparse
import json
import logging
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Optional

from tqdm import tqdm

# Add parent directory to path to allow imports
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from src.video_agent.core.config import settings
from src.video_agent.core.fallback_runner import FallbackCallback, FallbackRunner
from src.video_agent.core.video_processor import find_video_files, process_video_file
from src.video_agent.input_limits import validate_task_max_workers
from src.video_agent.models.schemas import AnnotationResult, TagEnum, VideoAnnotation
from src.video_agent.time_utils import utc_now
from src.video_agent.utils.security_utils import SensitiveDataFilter


# Configure logging
def setup_logging() -> None:
    """Configures logging based on settings."""
    log_format = "%(asctime)s - %(levelname)s - %(name)s - %(message)s"
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
        if settings.log_file:
            handlers.append(logging.FileHandler(settings.log_file))
        logging.basicConfig(
            level=getattr(logging, settings.log_level.upper(), logging.INFO),
            format=log_format,
            handlers=handlers,
        )
    from .utils.security_utils import install_sensitive_logging_filter

    install_sensitive_logging_filter()


logger = logging.getLogger(__name__)

EXIT_SUCCESS = 0
EXIT_USAGE_ERROR = 2
EXIT_CONFIGURATION_ERROR = 3
EXIT_PROCESSING_ERROR = 4


class CliConfigurationError(Exception):
    """Authoritative Provider settings cannot produce a usable CLI runtime."""


@dataclass
class CliProviderRuntime:
    """Owned database session and unified fallback runner for one CLI invocation."""

    session: Any
    runner: FallbackRunner

    def close(self) -> None:
        self.session.close()


def load_provider_runtime(
    on_fallback: Optional[FallbackCallback] = None,
) -> CliProviderRuntime:
    """Load the same authoritative Provider runtime used by Web and Agent."""
    from web.backend.database import SessionLocal, init_db
    from web.backend.services.authoritative_settings import (
        initialize_authoritative_settings,
    )
    from web.backend.services.provider_registry import (
        create_fallback_runner,
        validate_stored_provider_configuration,
    )

    init_db()
    db = SessionLocal()
    try:
        initialize_authoritative_settings(db)
        validate_stored_provider_configuration(db)
        runner = create_fallback_runner(db, on_fallback=on_fallback)
        return CliProviderRuntime(session=db, runner=runner)
    except Exception as error:
        db.close()
        if isinstance(error, CliConfigurationError):
            raise
        raise CliConfigurationError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    """Build the public command-line interface without touching runtime state."""
    parser = argparse.ArgumentParser(
        description="Video Annotation Agent - Automated video tagging and description.",
        epilog=(
            "Provider presets and fallback order come exclusively from the business "
            "database Setting rows. Environment variables only seed a new database."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version="video-annotate 1.0.0",
    )
    parser.add_argument(
        "input_directory",
        type=str,
        nargs="?",
        help="Path to the directory containing video files to process.",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help=(
            "Optional: Path to save the output JSON file. Defaults to "
            "data/output/annotation_results_TIMESTAMP.json"
        ),
    )
    parser.add_argument(
        "--workers",
        type=_parse_worker_count,
        default=5,
        help="Optional: Number of concurrent worker threads (1-20). Default is 5.",
    )
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help=(
            "Validate the database-backed Provider configuration without "
            "calling an external service."
        ),
    )
    return parser


def _parse_worker_count(raw_value: str) -> int:
    """Parse CLI concurrency through the shared Task resource boundary."""
    try:
        return validate_task_max_workers(int(raw_value))
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _report_configuration_error(error: CliConfigurationError) -> int:
    """Emit the stable, credential-safe CLI configuration failure contract."""
    detail = SensitiveDataFilter.filter_sensitive_data(str(error))
    print(f"Provider configuration is invalid: {detail}", file=sys.stderr)
    return EXIT_CONFIGURATION_ERROR


def cli(argv: Optional[list[str]] = None) -> int:
    """Run the console entry point and return a stable process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.validate_config:
        try:
            runtime = load_provider_runtime()
        except CliConfigurationError as error:
            return _report_configuration_error(error)
        try:
            print(
                "Provider configuration is valid. Fallback chain: "
                + " -> ".join(runtime.runner.provider_names)
            )
            return EXIT_SUCCESS
        finally:
            runtime.close()
    if args.input_directory is None:
        parser.error("input_directory is required unless --validate-config is used")
    if not os.path.isdir(args.input_directory):
        print(f"Input directory does not exist: {args.input_directory}", file=sys.stderr)
        return EXIT_USAGE_ERROR

    setup_logging()

    def report_fallback(event: dict[str, Any]) -> None:
        reason = SensitiveDataFilter.filter_sensitive_data(str(event.get("reason", "")))
        print(
            "Provider fallback: "
            f"{event.get('from_provider')} -> {event.get('to_provider')} ({reason})",
            file=sys.stderr,
        )

    try:
        runtime = load_provider_runtime(on_fallback=report_fallback)
    except CliConfigurationError as error:
        return _report_configuration_error(error)
    try:
        return main(
            args.input_directory,
            args.output,
            args.workers,
            runner=runtime.runner,
        )
    finally:
        runtime.close()


def process_single_video(video_path: str, runner: FallbackRunner) -> VideoAnnotation:
    """
    处理单个视频

    Args:
        video_path: 视频文件路径
        runner: 由权威 Provider 设置装配的降级链执行器

    Returns:
        视频标注结果
    """
    temp_dir = None

    try:
        # Step 1: Video Processing (Preprocessing)
        video_data = process_video_file(video_path)
        temp_dir = video_data.get("temp_dir")

        # Step 2: AI Analysis
        ai_result = runner.analyze_video(video_data)

        # Step 3: Construct VideoAnnotation
        validated_tags = []
        for tag_str in ai_result.get("tags", []):
            try:
                validated_tags.append(TagEnum(tag_str))
            except ValueError:
                logger.warning(f"Tag '{tag_str}' not recognized for {video_path}. Skipping.")

        if video_data.get("is_abnormal"):
            validated_tags = [TagEnum.ABNORMAL_VIDEO]

        annotation = VideoAnnotation(
            file_path=video_data["file_path"],
            description=ai_result.get("description", "No description generated."),
            tags=validated_tags,
            duration_seconds=video_data.get("duration_seconds"),
            is_abnormal=video_data.get("is_abnormal", False),
            abnormality_reason=video_data.get("abnormality_reason"),
            confidence_scores=ai_result.get("confidence_scores"),
            segments=ai_result.get("segments", []),
            provider_name=ai_result.get("provider_name") or runner.provider_names[0],
        )

        return annotation

    except Exception as e:
        safe_error = SensitiveDataFilter.filter_sensitive_data(str(e))
        logger.error(f"AI Analysis failed for {video_path}: {safe_error}")
        return VideoAnnotation(
            file_path=video_path,
            description="AI Analysis Failed",
            tags=[TagEnum.ABNORMAL_VIDEO],
            duration_seconds=None,
            is_abnormal=True,
            abnormality_reason=f"AI Analysis Error: {safe_error}",
            confidence_scores=None,
            provider_name=None,
        )
    finally:
        # 清理临时文件
        if temp_dir:
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
                logger.debug(f"Cleaned up temporary directory: {temp_dir}")
            except Exception as e:
                logger.warning(f"Failed to clean up temporary directory {temp_dir}: {e}")


def main(
    input_directory: str,
    output_json_path: Optional[str] = None,
    max_workers: int = 5,
    *,
    runner: FallbackRunner,
) -> int:
    """
    主执行函数：处理视频文件并生成标注结果

    工作流程：
    1. 查找输入目录中的所有视频文件
    2. 使用数据库权威配置装配的 Provider 降级链
    3. 并发处理视频文件（提取关键帧、AI分析）
    4. 聚合结果并保存到JSON文件

    Args:
        input_directory: 包含视频文件的输入目录
        output_json_path: 输出JSON文件路径。如果为None，使用默认路径
        max_workers: 并发处理的最大线程数

    Returns:
        稳定进程退出码

    Raises:
        无显式异常抛出，但会在日志中记录错误

    Example:
        CLI 入口负责装配 runner；调用方不应从环境变量另行创建 Provider。
    """
    max_workers = validate_task_max_workers(max_workers)
    start_time = utc_now()

    logger.info(f"Starting Video Annotation Agent")
    logger.info(f"Input Directory: {input_directory}")
    logger.info(f"Output Directory: {settings.output_json_directory}")
    logger.info(f"Max Workers: {max_workers}")
    logger.info(f"Provider fallback chain: {' -> '.join(runner.provider_names)}")

    # Step 1: Find all video files
    video_files = find_video_files(input_directory)

    if not video_files:
        logger.warning("No video files found in the input directory. Exiting.")
        return EXIT_SUCCESS

    logger.info(f"Found {len(video_files)} video files to process.")

    # Step 2: Process videos concurrently
    annotations = []
    successful_count = 0
    abnormal_count = 0
    failed_count = 0

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_video = {
            executor.submit(process_single_video, video_path, runner): video_path
            for video_path in video_files
        }

        with tqdm(total=len(video_files), desc="Processing Videos", unit="video") as pbar:
            for future in as_completed(future_to_video):
                video_path = future_to_video[future]
                try:
                    annotation = future.result()
                    annotations.append(annotation)

                    if annotation.is_abnormal:
                        if (
                            annotation.abnormality_reason
                            and "AI Analysis" in annotation.abnormality_reason
                        ):
                            failed_count += 1
                            logger.warning(
                                f"AI analysis failed: {annotation.file_path} - {annotation.abnormality_reason}"
                            )
                        else:
                            abnormal_count += 1
                            logger.debug(
                                f"Video abnormal: {annotation.file_path} - {annotation.abnormality_reason}"
                            )
                    else:
                        successful_count += 1

                    pbar.set_postfix_str(f"✓{successful_count} ⚠{abnormal_count} ✗{failed_count}")
                    pbar.update(1)

                except Exception as e:
                    logger.error(f"Exception in future for {video_path}: {e}", exc_info=True)
                    failed_count += 1
                    pbar.set_postfix_str(f"✓{successful_count} ⚠{abnormal_count} ✗{failed_count}")
                    pbar.update(1)

    # Step 3: Aggregate results into AnnotationResult
    end_time = utc_now()

    try:
        final_result = AnnotationResult(
            total_videos_processed=len(video_files),
            successful_annotations=successful_count,
            failed_annotations=failed_count,
            annotations=annotations,
            processing_start_time=start_time,
            processing_end_time=end_time,
            execution_metadata={
                "ai_provider": runner.provider_names[0],
                "provider_chain": runner.provider_names,
                "max_workers": max_workers,
                "input_directory": input_directory,
                "statistics": {
                    "successful": successful_count,
                    "abnormal_videos": abnormal_count,
                    "failed_analyses": failed_count,
                },
            },
        )

        # Step 4: Save to JSON
        if output_json_path is None:
            timestamp = utc_now().strftime("%Y%m%d_%H%M%S")
            output_json_path = os.path.join(
                settings.output_json_directory, f"annotation_results_{timestamp}.json"
            )

        with open(output_json_path, "w", encoding="utf-8") as f:
            json.dump(
                final_result.model_dump(mode="json"), f, indent=4, ensure_ascii=False, default=str
            )

        logger.info(f"\nProcessing Complete!")
        logger.info(f"Total Videos: {final_result.total_videos_processed}")
        logger.info(f"Successful: {successful_count}")
        logger.info(f"Abnormal Videos: {abnormal_count}")
        logger.info(f"Failed Analyses: {failed_count}")
        logger.info(f"Duration: {end_time - start_time}")
        logger.info(f"Results saved to: {output_json_path}")
        return EXIT_PROCESSING_ERROR if failed_count else EXIT_SUCCESS

    except Exception as e:
        logger.error(f"Error aggregating or saving results: {e}", exc_info=True)
        return EXIT_PROCESSING_ERROR


if __name__ == "__main__":
    try:
        sys.exit(cli())
    except KeyboardInterrupt:
        logger.warning("\nProcessing interrupted by user.")
        sys.exit(1)
    except Exception as e:
        logger.error(f"Fatal error in main execution: {e}", exc_info=True)
        sys.exit(1)
