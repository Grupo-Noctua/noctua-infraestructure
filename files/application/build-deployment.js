const s = $json;
if (!s.ready || s.phase !== 'ready') throw new Error('Infrastructure and SSM must be ready');
const c = s.config, out = s.applicationOutputs;
const keys = ['region', 'backend_image', 'frontend_image', 'db_password_parameter', 'dockerhub_credentials_parameter', 'tls_parameter', 'server_name', 'athena_enabled', 'backend_memory'];
const remote = Object.fromEntries(keys.map(key => [key, c[key]]));
Object.assign(remote, {backend_private_ip: out.BackendPrivateIp, database_private_ip: out.DatabasePrivateIp, database_volume_id: out.DatabaseVolumeId, backup_bucket: out.DatabaseBackupBucket, athena_database: s.analytics.GlueDatabaseName || '', athena_workgroup: s.analytics.AthenaWorkGroupName || 'primary'});
const unpack = 'import gzip,json,pathlib,sys; p=pathlib.Path(sys.argv[1]); d=json.loads(gzip.decompress((p/"package.json.gz").read_bytes())); [(p/n).write_bytes(d[n].encode("utf-8")) for n in ("remote_application.py","schema.sql","proposal.json") if n in d]';
if (c.n8n_proposal) remote.n8n_private_ip = s.analytics.N8nPrivateIp;
const frontends = [...(s.frontendInstanceIds || (out.FrontendAutoScalingGroupName ? [] : [out.FrontendInstanceId]))].sort();
const ids = [out.DatabaseInstanceId, out.BackendInstanceId, ...frontends, ...(c.n8n_proposal ? [s.analytics.N8nInstanceId] : [])];
if (!frontends.length || new Set(ids).size !== ids.length || ids.some(id => !/^i-[a-f0-9]{8,17}$/.test(id))) throw new Error('Missing, invalid or duplicate deployment instance IDs');
if (c.frontend_image_b && frontends.length < 2) throw new Error('frontend_image_b requires at least two frontend instances');
const images = [c.frontend_image, ...(c.frontend_image_b ? [c.frontend_image_b] : [])];
const frontendTargets = frontends.map((id, index) => [id, {...remote, frontend_image: images[index % images.length], frontend_asset_images: images}]);
const targets = [['database', out.DatabaseInstanceId, remote]];
if (c.n8n_proposal) {
  const proposal = {mysql_credential_id: 'noctua-mysql', ...c.n8n_proposal};
  const prefix = c.db_password_parameter.slice(0, c.db_password_parameter.lastIndexOf('/'));
  const writer = {
    region: c.region, n8n_private_ip: remote.n8n_private_ip,
    db_password_parameter: c.db_password_parameter,
    writer_password_parameter: prefix + '/n8n-password',
    mysql_ca_parameter: prefix + '/n8n-ca',
    n8n_api_key_parameter: proposal.api_key_parameter,
    initialize_writer_secret: true,
  };
  if (new Set([writer.db_password_parameter, writer.writer_password_parameter, writer.mysql_ca_parameter, writer.n8n_api_key_parameter]).size !== 4) {
    throw new Error('Password, API key, CA and reader password require separate SSM parameters');
  }
  targets.push(
    ['proposal-database', out.DatabaseInstanceId, writer],
    ['n8n-mysql', s.analytics.N8nInstanceId, {...writer, database_private_ip: remote.database_private_ip, mysql_credential_id: proposal.mysql_credential_id}],
    ['n8n-proposal', s.analytics.N8nInstanceId, {region: c.region, n8n_proposal: proposal}],
  );
}
targets.push(['backend', out.BackendInstanceId, remote],
  ...frontendTargets.map(([id, config]) => ['frontend-assets', id, config]),
  ...frontendTargets.map(([id, config]) => ['frontend', id, config]));
const steps = targets.map(([component, instanceId, config]) => {
  const context = Buffer.from(JSON.stringify(config), 'utf8').toString('base64');
  return {component, instanceId, ...(component === 'frontend' ? {image: config.frontend_image} : {}), commands: [
    'set -eu', 'umask 077', 'work=$(mktemp -d)', `trap 'rm -rf "$work"' EXIT`,
    `printf '%s' '${s.packageBase64}' | base64 -d > "$work/package.json.gz"`,
    `echo "${s.packageSha256}  $work/package.json.gz" | sha256sum -c -`,
    `python3 -c '${unpack}' "$work"`,
    `printf '%s' '${context}' | base64 -d > "$work/config.json"`,
    `python3 "$work/remote_application.py" ${component} "$work/config.json"`
  ]};
});
for (const step of steps) if (Buffer.byteLength(JSON.stringify({DocumentName: 'AWS-RunShellScript', InstanceIds: [step.instanceId], Parameters: {commands: step.commands, executionTimeout: ['3600']}})) > 60000) throw new Error('SSM request too large; move the deployment bundle to S3');
return [{json: {region: c.region, stackName: c.stack_name, frontendIp: out.FrontendPublicIp, frontendDnsName: out.FrontendLoadBalancerDnsName, frontendUrl: c.tls_parameter ? 'https://' + c.server_name : 'http://' + (out.FrontendLoadBalancerDnsName || out.FrontendPublicIp), athenaEnabled: c.athena_enabled, infrastructure: {action: s.infrastructureAction, stackId: s.stackId, changeSetId: s.changeSetId}, startedAt: s.startedAt, steps, stepIndex: 0, results: []}}];
