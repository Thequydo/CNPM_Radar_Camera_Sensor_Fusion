# -*- coding: utf-8 -*-
"""Gói mô phỏng tách biệt (sim/) phục vụ tạo dữ liệu đa mức nhiễu và đánh giá ghép cặp Radar–Camera."""

from sim.scenario import NOISE_PROFILES, ScenarioConfig, ScenarioFrame, generate_scenarios
from sim.radar_model import simulate_radar_frame
from sim.camera_model import simulate_camera_frame
from sim.dataset import (
    build_scenario_split_dataset,
    evaluate_associators_multinoise,
    export_dataset_npz,
)

__all__ = [
    "NOISE_PROFILES",
    "ScenarioConfig",
    "ScenarioFrame",
    "generate_scenarios",
    "simulate_radar_frame",
    "simulate_camera_frame",
    "build_scenario_split_dataset",
    "evaluate_associators_multinoise",
    "export_dataset_npz",
]
