"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.station_register import StationRegisterService
from app.services.water_quality import WaterQualityService
from app.services.plankton_survey import PlanktonSurveyService
from app.services.benthos_survey import BenthosSurveyService
from app.services.sediment_analysis import SedimentAnalysisService
from app.services.nutrient_monitor import NutrientMonitorService
from app.services.red_tide_alert import RedTideAlertService
from app.services.meteorological_obs import MeteorologicalObsService
from app.services.current_measure import CurrentMeasureService
from app.services.biodiversity_index import BiodiversityIndexService
from app.services.pollution_source import PollutionSourceService
from app.services.habitat_map import HabitatMapService
from app.services.equipment_deploy import EquipmentDeployService
from app.services.station_handover import StationHandoverService
from app.services.data_calibration import DataCalibrationService
from app.services.research_voyage import ResearchVoyageService
from app.services.model_simulation import ModelSimulationService
from app.services.assessment_report import AssessmentReportService
from app.services.cooperation_unit import CooperationUnitService

SERVICES: dict[str, BaseModuleService] = {
    "station_register": StationRegisterService(),
    "water_quality": WaterQualityService(),
    "plankton_survey": PlanktonSurveyService(),
    "benthos_survey": BenthosSurveyService(),
    "sediment_analysis": SedimentAnalysisService(),
    "nutrient_monitor": NutrientMonitorService(),
    "red_tide_alert": RedTideAlertService(),
    "meteorological_obs": MeteorologicalObsService(),
    "current_measure": CurrentMeasureService(),
    "biodiversity_index": BiodiversityIndexService(),
    "pollution_source": PollutionSourceService(),
    "habitat_map": HabitatMapService(),
    "equipment_deploy": EquipmentDeployService(),
    "station_handover": StationHandoverService(),
    "data_calibration": DataCalibrationService(),
    "research_voyage": ResearchVoyageService(),
    "model_simulation": ModelSimulationService(),
    "assessment_report": AssessmentReportService(),
    "cooperation_unit": CooperationUnitService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
