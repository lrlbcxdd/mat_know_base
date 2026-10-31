from pathlib import Path

from mkb.ingest.worker import detect_mime
from mkb.processors.dataframe_processor import CSVProcessor


def test_csv_in_chinese_directory_can_be_detected_and_processed(tmp_path: Path):
    directory = tmp_path / "矿化文献"
    directory.mkdir()
    source = directory / "测试材料.csv"
    data = b"name,value\nprobe,1\n"
    source.write_bytes(data)

    mime_type = detect_mime(source)
    assert mime_type.startswith("text/"), mime_type
    processor = CSVProcessor()
    assert processor.can_process(mime_type, source.name)
    result = processor.process(data, source.name)
    assert result.error is None
    assert result.output_format == "parquet"
    assert result.content
