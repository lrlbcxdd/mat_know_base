import io

import pandas as pd
import pytest

from mkb.processors.dataframe_processor import CSVProcessor


@pytest.mark.parametrize("data, expected", [
    (b"name,value\nTemporary environment verification only,1\n",
     {"name": ["Temporary environment verification only"], "value": [1]}),
    (b'name;value\n"alpha,beta,gamma,delta";2\n',
     {"name": ["alpha,beta,gamma,delta"], "value": [2]}),
])
def test_csv_preserves_columns_when_values_contain_other_delimiters(data, expected):
    result = CSVProcessor().process(data, "data.csv")
    assert result.error is None
    assert pd.read_parquet(io.BytesIO(result.content)).to_dict("list") == expected
