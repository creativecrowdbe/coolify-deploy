# coolify-deploy

Woodpecker plugin that deploys applications on our Coolify (`https://clfy0.creativecrowd.be`) and waits until each one is
running. Image: `creativecrowd/woodpecker-coolify-deploy`.

```yaml
  deploy:
    image: creativecrowd/woodpecker-coolify-deploy:2
    depends_on: [publish]
    settings:
      api_token:
        from_secret: coolify_bearer
      applications: [my-app-api, my-app-web]
```

No secret per repository: `coolify_bearer` is a global Woodpecker secret that only this plugin can use. The step therefore
cannot have `commands`, `entrypoint` or `environment`.

| Setting | Default | |
|---|---|---|
| `api_token` | required | Coolify API token with the permissions `read` and `deploy` |
| `applications` | required | Names or uuids, deployed in this order. A failed deploy stops the rest |
| `force` | `false` | Rebuild without cache |
| `timeout` | `900` | Seconds to wait per application |
| `poll` | `5` | Seconds between two status checks |
| `coolify_server` | our Coolify | Any other server is refused, so a pipeline cannot send the shared token elsewhere |

All names are looked up before the first deploy, so a typo deploys nothing. If several applications have the same name, use
the uuid. Coolify pulls the image tag set on the application, usually `latest`: push that tag before this step.

## Version 1 settings

`project_uuid` (one uuid, also of a Coolify service) still works. It starts the deploy without waiting for it. New in
version 2: the step fails when Coolify refuses the deploy; version 1 always succeeded. `image` never did anything.

## The global secret

Woodpecker: Admin settings > Secrets > `coolify_bearer`, "only available for these plugins":
`creativecrowd/woodpecker-coolify-deploy`, events push, tag, deployment, cron and manual. **Not pull request.**

## Development

```bash
python3 -m unittest discover tests        # needs curl and jq
```

`.woodpecker/build.yml` runs the tests on every pull request. On `main` it also publishes the image with the tags `2`,
`latest` and the short commit SHA. Every project uses the new version from its next deploy.

**Going back:** set the plugin's tag to an older short SHA in the pipeline that has the problem, or revert the commit here.

Woodpecker secrets of this repository, for the events push and manual and only for the plugin `plugins/kaniko`:
`dockerhub_username` and `dockerhub_token` (a Docker Hub access token with read and write).
