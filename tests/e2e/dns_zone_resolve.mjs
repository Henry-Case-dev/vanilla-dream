// One cold, private resolver per observation. No lookup() or system fallback.
import { Resolver } from 'node:dns/promises'

const [zone, ...servers] = process.argv.slice(2)
if (zone !== 'radio.test' || !servers.length || servers.some(server =>
  !/^127\.0\.0\.[1-4]:\d+$/.test(server) || Number(server.split(':')[1]) < 1024
)) throw Error('Expected the isolated radio.test fixture')

const resolver = new Resolver({ timeout: 300, tries: 2 })
resolver.setServers(servers)
try {
  const addresses = await resolver.resolve4(zone, { ttl: true })
  const soa = await resolver.resolveSoa(zone)
  const ns = await resolver.resolveNs(zone)
  console.log(JSON.stringify({ addresses, soa, ns: ns.sort() }))
} catch (error) {
  console.log(JSON.stringify({ error: error.code }))
  process.exitCode = 1
}
