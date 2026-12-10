"""Tests for unified Validator gRPC servicers (OPA wrapper, Native, Ansible migration).

All servicers are now async (grpc.aio), so tests use pytest-asyncio.
"""

import pytest

from apme.v1 import common_pb2


class FakeGrpcContext:
    """Minimal stub for grpc.ServicerContext. Use cast when passing to servicers."""

    def set_code(self, code: type) -> None:
        """Stub for set_code.

        Args:
            code: gRPC status code type.
        """
        pass

    def set_details(self, details: str) -> None:
        """Stub for set_details.

        Args:
            details: Error details string.
        """
        pass


class TestDiagnosticsProtoMessages:
    """Verify the diagnostics proto messages work correctly."""

    def test_rule_timing(self) -> None:
        """RuleTiming proto holds rule_id, elapsed_ms, violations."""
        rt = common_pb2.RuleTiming(rule_id="L024", elapsed_ms=5.2, violations=3)
        assert rt.rule_id == "L024"
        assert rt.elapsed_ms == pytest.approx(5.2)
        assert rt.violations == 3

    def test_validator_diagnostics(self) -> None:
        """ValidatorDiagnostics proto holds validator metadata."""
        rt = common_pb2.RuleTiming(rule_id="L024", elapsed_ms=5.2, violations=3)
        diag = common_pb2.ValidatorDiagnostics(
            validator_name="opa",
            request_id="req-1",
            total_ms=42.0,
            files_received=10,
            violations_found=5,
            rule_timings=[rt],
            metadata={"key": "value"},
        )
        assert diag.validator_name == "opa"
        assert diag.total_ms == pytest.approx(42.0)
        assert len(diag.rule_timings) == 1
        assert diag.metadata["key"] == "value"

    def test_scan_diagnostics(self) -> None:
        """ScanDiagnostics proto holds engine and validator stats."""
        from apme.v1 import engine_pb2

        vd = common_pb2.ValidatorDiagnostics(validator_name="native", total_ms=10.0)
        sd = engine_pb2.ScanDiagnostics(
            engine_parse_ms=5.0,
            engine_annotate_ms=8.0,
            engine_total_ms=20.0,
            files_scanned=3,
            graph_nodes_built=1,
            total_violations=7,
            validators=[vd],
            fan_out_ms=15.0,
            total_ms=50.0,
        )
        assert sd.engine_parse_ms == pytest.approx(5.0)
        assert sd.engine_total_ms == pytest.approx(20.0)
        assert len(sd.validators) == 1
        assert sd.validators[0].validator_name == "native"
        assert sd.total_ms == pytest.approx(50.0)


class TestCliDiagnosticsDisplay:
    """Verify the CLI diagnostics formatting functions."""

    def test_fmt_ms_sub_1(self) -> None:
        """_fmt_ms formats sub-millisecond as '<1ms'."""
        from apme_engine.cli.output import fmt_ms

        assert fmt_ms(0.5) == "<1ms"

    def test_fmt_ms_normal(self) -> None:
        """_fmt_ms formats milliseconds with 'ms' suffix."""
        from apme_engine.cli.output import fmt_ms

        assert fmt_ms(42.3) == "42ms"

    def test_fmt_ms_seconds(self) -> None:
        """_fmt_ms formats seconds with 's' suffix."""
        from apme_engine.cli.output import fmt_ms

        assert fmt_ms(1500.0) == "1.5s"

    def test_diag_to_dict(self) -> None:
        """_diag_to_dict converts ScanDiagnostics to dict."""
        from apme.v1 import engine_pb2
        from apme_engine.cli.output import diag_to_dict as _diag_to_dict

        vd = common_pb2.ValidatorDiagnostics(
            validator_name="native",
            total_ms=10.5,
            files_received=2,
            violations_found=3,
            rule_timings=[common_pb2.RuleTiming(rule_id="L026", elapsed_ms=4.2, violations=2)],
            metadata={"foo": "bar"},
        )
        sd = engine_pb2.ScanDiagnostics(
            engine_parse_ms=5.0,
            engine_annotate_ms=8.0,
            engine_total_ms=20.0,
            files_scanned=3,
            graph_nodes_built=1,
            total_violations=7,
            validators=[vd],
            fan_out_ms=15.0,
            total_ms=50.0,
        )
        result = _diag_to_dict(sd)
        assert result["engine_parse_ms"] == 5.0
        assert result["total_ms"] == 50.0
        validators = result["validators"]
        assert isinstance(validators, list) and len(validators) == 1
        v = validators[0]
        assert isinstance(v, dict)
        assert v["validator_name"] == "native"
        assert v["total_ms"] == 10.5
        rule_timings = v.get("rule_timings")
        assert isinstance(rule_timings, list) and len(rule_timings) == 1
        rt0 = rule_timings[0]
        assert isinstance(rt0, dict) and rt0.get("rule_id") == "L026"
        assert v["metadata"] == {"foo": "bar"}

    def test_print_diagnostics_v_no_crash(self, capsys: pytest.CaptureFixture[str]) -> None:
        """_print_diagnostics_v prints without crashing.

        Args:
            capsys: Pytest output capture fixture.

        """
        from apme.v1 import engine_pb2
        from apme_engine.cli.output import print_diagnostics_v as _print_diagnostics_v

        vd = common_pb2.ValidatorDiagnostics(
            validator_name="native",
            total_ms=10.5,
            violations_found=3,
            rule_timings=[common_pb2.RuleTiming(rule_id="L026", elapsed_ms=4.2, violations=2)],
        )
        sd = engine_pb2.ScanDiagnostics(
            engine_parse_ms=5.0,
            engine_total_ms=20.0,
            validators=[vd],
            fan_out_ms=15.0,
            total_ms=50.0,
        )
        _print_diagnostics_v(sd)
        captured = capsys.readouterr()
        assert "Engine:" in captured.err
        assert "Native" in captured.err
        assert "L026" in captured.err

    def test_print_diagnostics_vv_no_crash(self, capsys: pytest.CaptureFixture[str]) -> None:
        """_print_diagnostics_vv prints verbose output without crashing.

        Args:
            capsys: Pytest output capture fixture.

        """
        from apme.v1 import engine_pb2
        from apme_engine.cli.output import print_diagnostics_vv as _print_diagnostics_vv

        vd = common_pb2.ValidatorDiagnostics(
            validator_name="opa",
            total_ms=25.0,
            violations_found=5,
            rule_timings=[
                common_pb2.RuleTiming(rule_id="opa_query", elapsed_ms=20.0, violations=5),
                common_pb2.RuleTiming(rule_id="L024", elapsed_ms=0.0, violations=3),
            ],
            metadata={"opa_query_ms": "20.0"},
        )
        sd = engine_pb2.ScanDiagnostics(
            engine_parse_ms=5.0,
            engine_annotate_ms=3.0,
            engine_total_ms=20.0,
            files_scanned=4,
            graph_nodes_built=2,
            validators=[vd],
            fan_out_ms=25.0,
            total_ms=60.0,
        )
        _print_diagnostics_vv(sd)
        captured = capsys.readouterr()
        assert "Engine:" in captured.err
        assert "Opa" in captured.err
        assert "opa_query" in captured.err
        assert "L024" in captured.err
        assert "metadata:" in captured.err
