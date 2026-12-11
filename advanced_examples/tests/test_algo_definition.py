"""Offline tests of AlgoBuilder.algo_definition and the JSON built by algo_builder_orders.py."""
import json
import unittest
from datetime import datetime, timezone
from unittest import mock

import algo_builder_orders
from AlgoBuilder.algo_definition import algo_node, block_names, native_order, to_json
from AlgoParams import IcebergAlgo_pb2, JoinAlgo_pb2, OffsetAlgo_pb2, PegAlgo_pb2, UniformSlicerAlgo_pb2


class AlgoDefinitionTests(unittest.TestCase):

    def test_native_order(self):
        self.assertEqual(native_order(), {'@type': 'Limit'})
        self.assertEqual(native_order('Market'), {'@type': 'Market'})

    def test_algo_node_uses_message_name_proto_field_names_and_child(self):
        peg = PegAlgo_pb2.Peg(tick_offset=2, dont_retreat_with_market=True)
        node = algo_node(peg, native_order())
        self.assertEqual(node, {'@type': 'Peg', 'tick_offset': 2, 'dont_retreat_with_market': True,
                                'child': {'@type': 'Limit'}})

    def test_unset_optional_parameters_are_left_out(self):
        self.assertEqual(algo_node(PegAlgo_pb2.Peg(), native_order()), {'@type': 'Peg', 'child': {'@type': 'Limit'}})

    def test_missing_required_parameter_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Iceberg: required parameters are not set: show_quantity'):
            algo_node(IcebergAlgo_pb2.Iceberg(), native_order())

    def test_child_must_be_a_node(self):
        with self.assertRaises(ValueError):
            algo_node(PegAlgo_pb2.Peg(), {'tick_offset': 1})
        with self.assertRaises(ValueError):
            algo_node(PegAlgo_pb2.Peg(), 'Limit')

    def test_64_bit_integers_are_json_numbers(self):
        iceberg = algo_node(IcebergAlgo_pb2.Iceberg(show_quantity=5_000_000_000), native_order())
        self.assertEqual(iceberg['show_quantity'], 5_000_000_000)
        join = JoinAlgo_pb2.Join()
        join.join_threshold.absolute = 7_000_000_000
        self.assertEqual(algo_node(join, native_order())['join_threshold'], {'absolute': 7_000_000_000})

    def test_nested_message_and_timestamp(self):
        slicer = UniformSlicerAlgo_pb2.UniformSlicer(interval_in_seconds=30)
        slicer.duration.max_duration_in_minutes = 10
        slicer.duration.start_time.FromDatetime(datetime(2026, 10, 28, 14, 30, tzinfo=timezone.utc))
        node = algo_node(slicer, native_order())
        self.assertEqual(node['duration'], {'start_time': '2026-10-28T14:30:00Z', 'max_duration_in_minutes': 10.0})

    def test_name_defaults_to_block_names(self):
        tree = algo_node(UniformSlicerAlgo_pb2.UniformSlicer(),
                         algo_node(OffsetAlgo_pb2.Offset(), native_order()))
        self.assertEqual(block_names(tree), 'UniformSlicer -> Offset')
        self.assertEqual(json.loads(to_json(tree))['@algo_template_name'], 'UniformSlicer -> Offset')
        self.assertEqual(json.loads(to_json(tree, 'My algo'))['@algo_template_name'], 'My algo')
        self.assertNotIn('@algo_template_name', tree, "to_json must not modify the tree")

    def test_to_json_is_compact(self):
        self.assertNotIn(' ', to_json(algo_node(PegAlgo_pb2.Peg(tick_offset=1), native_order())))


class SampleDefinitionTests(unittest.TestCase):
    """The JSON sent by algo_builder_orders.py with its default settings (verified on the demo server)."""

    def test_default_definition(self):
        self.assertEqual(json.loads(algo_builder_orders.build_algo_definition()), {
            '@type': 'UniformSlicer',
            'duration': {'max_duration_in_minutes': 10.0},
            'interval_in_seconds': 30,
            'order_size_override': 5,
            'single_working_child_allowed': True,
            'child': {
                '@type': 'Peg', 'tick_offset': 2, 'dont_retreat_with_market': True,
                'child': {
                    '@type': 'Iceberg', 'show_quantity': 1, 'pause_between_orders_ms': 0,
                    'child': {'@type': 'Limit'}}},
            '@algo_template_name': 'UniformSlicer -> Peg -> Iceberg',
        })

    def test_settings_are_applied(self):
        with mock.patch.multiple(algo_builder_orders, PEG_TICK_OFFSET=-1, ICEBERG_SHOW_QTY=3, SLICE_SIZE=2,
                                 START_DELAY_SECONDS=60):
            definition = json.loads(algo_builder_orders.build_algo_definition('Custom'))
        self.assertEqual(definition['child']['tick_offset'], -1)
        self.assertEqual(definition['child']['child']['show_quantity'], 3)
        self.assertEqual(definition['order_size_override'], 2)
        self.assertIn('start_time', definition['duration'])
        self.assertEqual(definition['@algo_template_name'], 'Custom')


if __name__ == '__main__':
    unittest.main()
