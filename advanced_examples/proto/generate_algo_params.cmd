@echo off
rem Generates AlgoParams\*_pb2.py from the algo parameter protos in proto\AlgoParams.
rem Works from any folder; uses protoc.exe and google\protobuf\timestamp.proto from the proto folder of the
rem WebAPIPythonSamples checkout.
pushd "%~dp0"
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ArrivalPriceAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\BasketAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\CostModel.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\CoverAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\DeltaHedgeAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\EntryBracketAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\HedgeAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\IcebergAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ImpactModel.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\InternalSpreaderOrder.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\IWouldPriceSignalAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\JoinAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\LeanAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\LimitPriceAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\OCOAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\OffsetAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\OnTrigger.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\OptimalSizeAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\OptimalTSignalAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\PayupAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\PegAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\POVAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\PriceOffsetAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ProfitAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ProRataAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\QuantityMeasure.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\QuoterAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\QuotingParams.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ScaleAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\ScratchAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\SimpleTimeSlicerAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\SlicerAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\SniperAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\SplitterAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TacticalAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TimeDuration.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TimeSliceAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TopAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TrailingStopAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TriggerOrder.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\TriggerPriceType.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\UDSAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\UniformSlicerAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\VolaAlgo.proto
"%~dp0..\..\proto\protoc.exe" -I. -I"%~dp0..\..\proto" --python_out=..\ AlgoParams\VWAPAlgo.proto
popd
