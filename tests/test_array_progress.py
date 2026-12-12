"""Progress for Slurm array tasks whose logs are named after the task's own JobId."""
import asyncio
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

from scnet_widget.calculation import array_labels, calculation_labels
from scnet_widget.eta import estimate_progress, eta_labels
from scnet_widget.log_discovery import (SCRIPT_MARKER, discovery_paths, log_read_script,
                                     read_log_records, scheduler_job_id)
from scnet_widget.monitor import ARRAY_MARKER, parse_array, parse_progress
from helpers import bash_executable
from test_log_discovery import LogDiscoveryTests

TASK = ("/home/user\nJobId=1000107 ArrayJobId=1000100 ArrayTaskId=6 JobName=scf "
        "WorkDir=/home/user/calc StdOut=/home/user/calc/scf-1000100_6.out\n")
SCRIPT = ("cd ifc/sc64\nprintf -v snapshot 'disp%04d' \"$SLURM_ARRAY_TASK_ID\"\n"
          "attempt=$(mktemp \"qe/$snapshot.$SLURM_JOB_ID.attempt.XXXXXX\")\n"
          "srun pw.x -in \"$attempt.in\" > \"$attempt\"\n"
          "echo done > \"logs/scf_${SLURM_JOB_ID}.log\"\n")
SACCT = """1000100_0|COMPLETED|739
1000100_1|COMPLETED|1921
1000100_2|COMPLETED|1800
1000100_3|COMPLETED|1655
1000100_4|COMPLETED|1720
1000100_5|COMPLETED|1851
1000100_6|COMPLETED|1702
1000100_7|RUNNING|1254
1000100_8|RUNNING|608
1000100_9|RUNNING|409
1000100_10|RUNNING|20
1000100_[11-24%6]|PENDING|0
"""
PW_RUNNING = """
     Program PWSCF v.7.2 starts on  8Dec2026 at 23:39:10
     convergence threshold     =       1.0E-10
     iteration #  9     ecut=    80.00 Ry     beta= 0.50
     estimated scf accuracy    <       0.00000282 Ry
     iteration # 10     ecut=    80.00 Ry     beta= 0.50
     estimated scf accuracy    <       0.00000036 Ry
"""
PW_CONVERGED_TAIL = """
     Program PWSCF v.7.2 starts on  8Dec2026 at 23:39:10
    -28.2984 -28.2983 -28.2982
     highest occupied level (ev):     6.1661
!    total energy              =   -6938.88521392 Ry
     estimated scf accuracy    <          2.6E-11 Ry
     convergence has been achieved in  16 iterations
"""


class ArrayTaskDiscoveryTests(unittest.TestCase):
    def test_array_task_uses_its_own_scheduler_job_id(self):
        self.assertEqual(scheduler_job_id(TASK, "1000100_6"), "1000107")
        self.assertIsNone(scheduler_job_id(TASK, "1000100_7"))
        pending = "/home/user\nJobId=1000100 ArrayJobId=1000100 ArrayTaskId=11-24 WorkDir=/home/user/calc\n"
        self.assertIsNone(scheduler_job_id(pending, "1000100_11"))
        self.assertEqual(scheduler_job_id("/home/user\nJobId=101 WorkDir=/home/user/calc\n", "101"), "101")
        self.assertIsNone(scheduler_job_id("/home/user\nJobId=102 WorkDir=/home/user/calc\n", "101"))

    def test_job_variables_expand_to_the_task_job_id(self):
        folder, paths = discovery_paths(TASK+SCRIPT_MARKER+"\n"+SCRIPT, "1000100_6")
        self.assertEqual(folder, "calc")
        self.assertIn("calc/ifc/sc64/logs/scf_1000107.log", paths)
        self.assertNotIn("calc/ifc/sc64/logs/scf_1000100_6.log", paths)
        # The mktemp target cannot be resolved statically; the bounded tree search covers it.
        body = log_read_script("1000100_6", folder, paths, scheduler_id="1000107")
        self.assertIn("-maxdepth 4", body)
        self.assertIn("(^|[^0-9])1000107([^0-9]|$)", body)
        self.assertNotIn("-maxdepth 4", log_read_script("1000100_6", folder, paths))
        self.assertNotIn("-maxdepth 4", log_read_script("101", ".", [], scheduler_id="101"))

    @unittest.skipUnless(bash_executable(), "bash is required")
    def test_generated_shell_finds_nested_attempt_and_skips_inputs_binaries_and_other_jobs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            qe = root/"calc/ifc/sc64/qe"
            qe.mkdir(parents=True)
            (qe/"disp0006.1000107.attempt.RmA3pw").write_text(PW_RUNNING, encoding="utf8")
            (qe/"disp0006.1000107.attempt.RmA3pw.in").write_text("&control\n/\n", encoding="utf8")
            (qe/"disp0007.1000143.attempt.Yv3G9O").write_text("other task", encoding="utf8")
            (qe/"disp0008.10001070.attempt.AAAAAA").write_text("longer id", encoding="utf8")
            (qe/"wfc.1000107.bin").write_bytes(b"\0\1\2\3"*64)
            scratch = root/"calc/ifc/sc64/scratch/disp0006.1000107.x"
            scratch.mkdir(parents=True)
            (scratch/"pw.1000107.out").write_text("scratch copy", encoding="utf8")
            (root/"calc/scf-1000100_6.out").write_text("Slurm PMI-2 client\n", encoding="utf8")
            body = log_read_script("1000100_6", "calc", ["calc/scf-1000100_6.out"], scheduler_id="1000107")
            # pwd -P gives the root in the shell's own form (Git Bash: /c/...).
            command = "set -eu\nexport LC_ALL=C\ncd "+shlex.quote(root.as_posix())+"\nroot=$(pwd -P)\n"+body
            result = subprocess.run([bash_executable()], input=command.encode(), capture_output=True,
                                    timeout=30, check=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
            stdout = result.stdout.decode("utf8").replace("\r\n", "\n")
            paths = sorted(path for path, _, _ in read_log_records(stdout))  # each file once
            self.assertEqual(paths, ["calc/ifc/sc64/qe/disp0006.1000107.attempt.RmA3pw",
                                     "calc/scf-1000100_6.out"])


class ArrayProgressTests(unittest.TestCase):
    def test_sacct_array_records_expand_pending_ranges(self):
        result = parse_array(SACCT, "1000100_7")
        self.assertEqual((result["array_total"], result["array_done"], result["array_running"],
                          result["array_pending"], result["array_failed"]), (25, 7, 4, 14, 0))
        self.assertEqual(result["array_task_typical_s"], 1720)
        # 14 pending + remaining time of four running tasks, over four parallel slots.
        expected = (14*1720 + (1720-1254) + (1720-608) + (1720-409) + (1720-20))/4
        self.assertEqual(result["array_eta_s"], round(expected))
        label, fraction = array_labels(result)
        self.assertIn("7/25", label)
        self.assertAlmostEqual(fraction, 0.28)

    def test_failures_are_counted_and_inconsistent_records_are_rejected(self):
        result = parse_array("101_0|FAILED|50\n101_1|RUNNING|30\n101_2|PENDING|0\n", "101_1")
        self.assertEqual((result["array_failed"], result["array_done"]), (1, 0))
        self.assertNotIn("array_eta_s", result)
        self.assertEqual(parse_array(SACCT, "1000100_99"), {})
        self.assertEqual(parse_array("101_[0-x]|PENDING|0\n101_1|RUNNING|3\n", "101_1"), {})
        self.assertIsNone(array_labels({}))

    def test_array_estimate_is_used_only_when_the_task_has_no_counted_total(self):
        progress = {**parse_array(SACCT, "1000100_7"), "eta_state": "unavailable"}
        value, note = eta_labels(progress, recent=True, running=True)
        self.assertTrue(value.startswith("数组全部完成约需"))
        self.assertIn("7 个已完成任务", note)
        self.assertEqual(eta_labels({**progress, "eta_state": "error"}, recent=True, running=True)[0],
                         "预计剩余：暂停估算")
        kept = estimate_progress(progress, now=1000.0)
        self.assertEqual(kept["array_eta_s"], progress["array_eta_s"])


class QuantumEspressoScfTests(unittest.TestCase):
    def test_running_force_scf_reports_iteration_accuracy_and_threshold(self):
        progress = parse_progress(PW_RUNNING, "calc/ifc/sc64/qe/disp0006.1000107.attempt.RmA3pw")
        self.assertEqual((progress["phase"], progress["scf_iteration"]), ("force_scf", 10))
        self.assertEqual(progress["scf_threshold_ry"], 1e-10)
        title, value, note, _ = calculation_labels(progress)
        self.assertEqual((title, value), ("位移受力 · SCF", "SCF 第 10 步"))
        self.assertIn("精度 3.60e-07 / 阈值 1e-10", note)
        # A new step clears nothing: the previous step's accuracy stays visible.
        progress = parse_progress(PW_RUNNING+"     iteration # 11     ecut=    80.00 Ry\n", "qe/disp0006.x")
        self.assertEqual((progress["scf_iteration"], progress["scf_accuracy_ry"]), (11, 3.6e-07))

    def test_tail_after_convergence_is_not_reported_as_initializing(self):
        progress = parse_progress(PW_CONVERGED_TAIL, "qe/disp0006.1000107.attempt.RmA3pw")
        self.assertEqual(progress["phase_label"], "位移受力 · SCF 已收敛")
        self.assertEqual(progress["scf_iteration"], 16)
        self.assertTrue(progress["scf_converged"])
        self.assertIn("SCF 已收敛", calculation_labels(progress)[2])


class ArrayFetchTests(unittest.TestCase):
    def test_fetch_combines_array_summary_with_the_task_log(self):
        log = "calc/ifc/sc64/qe/disp0006.1000107.attempt.RmA3pw\0"+"20\0"+PW_RUNNING+"\0"
        driver = "calc/scf-1000100_6.out\0"+"30\0Slurm PMI-2 client\n\0"
        monitor = LogDiscoveryTests.make_monitor(None, [TASK+SCRIPT_MARKER+"\n"+SCRIPT,
                                                        SACCT+ARRAY_MARKER+"\n"+log+driver])
        result = asyncio.run(monitor.fetch_progress("1000100_6", None))
        self.assertEqual(result["log_path"], "calc/ifc/sc64/qe/disp0006.1000107.attempt.RmA3pw")
        self.assertEqual(result["scf_iteration"], 10)
        self.assertEqual((result["array_done"], result["array_total"]), (7, 25))
        body = monitor.bridge.bodies[1]
        self.assertIn("--jobs=1000100 ", body)
        self.assertIn("1000107", body)

    def test_array_summary_is_kept_when_no_log_location_is_known(self):
        metadata = "/home/user\nJobId=1000107 ArrayJobId=1000100 ArrayTaskId=6\n"+SCRIPT_MARKER+"\n"
        monitor = LogDiscoveryTests.make_monitor(None, [metadata, SACCT+ARRAY_MARKER+"\n"])
        result = asyncio.run(monitor.fetch_progress("1000100_6", None))
        self.assertEqual(result["array_done"], 7)
        self.assertIn("未发现日志位置", result["log_status"])


if __name__ == "__main__":
    unittest.main()
