from decimal import Decimal

import pytest

from optimizer.router import plan


def test_hand_calculation_and_budget():
    spec = {'cash_limit': '0.30', 'min_success': '0.90', 'models': [
        {'id': 'a', 'p': '0.6', 'f': '0.4', 'cash': '0.05', 'cap': '0.05',
         'repairs': [{'id': 'b', 'r': '0.8', 'cash': '0.25', 'cap': '0.25'}]},
        {'id': 'b', 'p': '0.92', 'f': '0.08', 'cash': '0.20', 'cap': '0.20'}]}
    result = plan(spec)
    assert result['selected']['repair'] == 'b'
    assert Decimal(result['selected']['cash']) == Decimal('0.15')
    assert Decimal(result['selected']['success']) == Decimal('0.92')
    spec['cash_limit'] = '0.25'
    assert plan(spec)['selected']['first'] == 'b'


def test_invalid_and_unknown():
    spec = {'models': [{'id': 'x', 'p': '0.7', 'f': '0.4'}]}
    with pytest.raises(ValueError):
        plan(spec)
    spec['models'][0]['f'] = '0.3'
    assert plan(spec)['selected'] is None
    assert plan(spec)['rejected'][0]['reason'] == 'unknown cost or cap'
