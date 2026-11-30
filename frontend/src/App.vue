<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">海洋环境监测数据分析系统</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "站点登记", path: "/station_register" }, { label: "停用移交", path: "/station_handover" }, { label: "水质监测", path: "/water_quality" }, { label: "浮游生物调查", path: "/plankton_survey" }, { label: "底栖生物调查", path: "/benthos_survey" }, { label: "沉积物分析", path: "/sediment_analysis" }, { label: "营养盐监测", path: "/nutrient_monitor" }, { label: "赤潮预警", path: "/red_tide_alert" }, { label: "海气观测", path: "/meteorological_obs" }, { label: "海流测量", path: "/current_measure" }, { label: "生物多样性评估", path: "/biodiversity_index" }, { label: "污染源排查", path: "/pollution_source" }, { label: "栖息地制图", path: "/habitat_map" }, { label: "设备部署", path: "/equipment_deploy" }, { label: "数据校准", path: "/data_calibration" }, { label: "调查航次", path: "/research_voyage" }, { label: "模型模拟", path: "/model_simulation" }, { label: "评价报告", path: "/assessment_report" }, { label: "协作单位", path: "/cooperation_unit" }]
</script>
