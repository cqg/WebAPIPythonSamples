"""Offline checks of the AlgoParams package (copies of the algo server's parameter messages)."""
import glob
import importlib
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def proto_names():
    return sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(ROOT, 'proto', 'AlgoParams', '*.proto')))


def pb2_names():
    return sorted(os.path.basename(p)[:-len('_pb2.py')] for p in glob.glob(os.path.join(ROOT, 'AlgoParams', '*_pb2.py')))


def load_all():
    return {name: importlib.import_module(f'AlgoParams.{name}_pb2') for name in pb2_names()}


class AlgoParamsTests(unittest.TestCase):

    def test_every_proto_has_generated_python(self):
        self.assertTrue(proto_names())
        self.assertEqual(proto_names(), pb2_names())

    def test_all_modules_load_together(self):
        modules = load_all()
        for name, module in modules.items():
            self.assertEqual(module.DESCRIPTOR.name, f'AlgoParams/{name}.proto')
            self.assertIn(module.DESCRIPTOR.package, ('bts.algo.params', 'bts.spark'))

    def test_child_fields_are_json_structs(self):
        blocks = 0
        for module in load_all().values():
            for message in module.DESCRIPTOR.message_types_by_name.values():
                for field in message.fields:
                    if field.name == 'child':
                        blocks += 1
                        self.assertEqual(field.message_type.full_name, 'google.protobuf.Struct', message.name)
        self.assertGreater(blocks, 20)

    def test_sample_blocks_match_server_field_numbers(self):
        from AlgoParams import IcebergAlgo_pb2, PegAlgo_pb2, TimeDuration_pb2, UniformSlicerAlgo_pb2

        def numbers(message):
            return {f.name: f.number for f in message.DESCRIPTOR.fields}

        self.assertEqual(numbers(UniformSlicerAlgo_pb2.UniformSlicer), {
            'duration': 10, 'interval_in_seconds': 20, 'order_size_override': 30,
            'single_working_child_allowed': 40, 'child': 100})
        self.assertEqual(numbers(PegAlgo_pb2.Peg), {'tick_offset': 1, 'dont_retreat_with_market': 2, 'child': 3})
        self.assertEqual(numbers(IcebergAlgo_pb2.Iceberg), {
            'show_quantity': 1, 'pause_between_orders_ms': 2, 'show_entire_parent_quantity': 3, 'child': 10})
        self.assertEqual(numbers(TimeDuration_pb2.TimeDuration), {
            'start_time': 11, 'end_time': 15, 'max_duration_in_minutes': 30, 'infer_start_time': 40})

    def test_removed_algos_are_not_shipped(self):
        self.assertNotIn('MmAlgo', proto_names())


if __name__ == '__main__':
    unittest.main()
