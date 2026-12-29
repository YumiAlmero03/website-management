<script setup lang="ts">
import type { Component } from 'vue'
import {
  Activity,
  BarChart3,
  Bell,
  BookOpen,
  CalendarDays,
  CheckSquare,
  Compass,
  FileText,
  GitCommitHorizontal,
  Globe,
  Layers,
  LayoutDashboard,
  Library,
  Link2,
  ListTodo,
  Newspaper,
  Plug,
  RadioTower,
  ScrollText,
  Search,
  Settings,
  Share2,
  Sparkles,
  Tags,
  Workflow,
} from 'lucide-vue-next'

const props = defineProps<{
  name: string
}>()

const ICON_MAP: Record<string, Component> = {
  LayoutDashboard,
  CheckSquare,
  Tags,
  Globe,
  Library,
  Share2,
  Compass,
  Search,
  FileText,
  GitCommitHorizontal,
  BookOpen,
  Newspaper,
  CalendarDays,
  Plug,
  Sparkles,
  Workflow,
  Layers,
  Link2,
  ListTodo,
  RadioTower,
  BarChart3,
  Bell,
  Activity,
  ScrollText,
  Settings,
}

const resolvedIcon = computed<Component>(() => ICON_MAP[props.name] || LayoutDashboard)
</script>

<template>
  <component
    :is="resolvedIcon"
    class="h-4 w-4 shrink-0"
    aria-hidden="true"
  />
</template>
