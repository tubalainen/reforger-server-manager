<script setup>
// Every player who has been on this team's servers (player history).
import { onMounted, ref } from 'vue'
import { api } from '../api'
import PlayerHistory from '../components/PlayerHistory.vue'

const servers = ref([])
onMounted(async () => {
  try {
    servers.value = (await api('/api/instances')).map((s) => ({ id: s.id, name: s.name }))
  } catch {
    servers.value = []
  }
})
</script>

<template>
  <div class="container">
    <h1 class="h3 mb-1">Players</h1>
    <p class="text-secondary mb-3">
      Who has joined your servers, from where and for how long: names, IP addresses,
      Steam, Bohemia and BattlEye ids, factions and Game Master use, read from each
      server's console log.
    </p>
    <PlayerHistory :servers="servers" />
  </div>
</template>
