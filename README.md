# coolify-deploy

Woodpecker plugin that deploys applications on our Coolify (`https://clfy0.creativecrowd.be`) and waits until each one is
running. Image: `creativecrowd/woodpecker-coolify-deploy`.

```yaml
  deploy:
    image: creativecrowd/woodpecker-coolify-deploy:3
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
| `api_token` | required | Coolify API token with the permissions `read` and `deploy`, and `write` for `image_tag` |
| `applications` | required | Names or uuids, deployed in this order. A failed deploy stops the rest |
| `image_tag` | | Tag or digest to deploy, see [Deploying an exact version](#deploying-an-exact-version). Empty: the tag set on the application |
| `force` | `false` | Rebuild without cache. Always on with `image_tag` |
| `timeout` | `900` | Seconds to wait per application |
| `poll` | `5` | Seconds between two status checks |
| `coolify_server` | our Coolify | Any other server is refused, so a pipeline cannot send the shared token elsewhere |

All names are looked up before the first deploy, so a typo deploys nothing. If several applications have the same name, use
the uuid. Coolify pulls the image tag set on the application, usually `latest`: push that tag before this step.

## Deploying an exact version

`image_tag` sets the tag on every application in `applications`, each one just before its deploy:

```yaml
    settings:
      api_token:
        from_secret: <a token that also has write>
      applications: [my-app-api, my-app-web]
      image_tag: "${CI_COMMIT_SHA:0:7}"
```

- Push that tag first, for all the images. Keep the quotes: YAML reads a short SHA such as `1234567` as a number.
- A digest works too: `sha256:<64 characters>`. It is the digest of one image, so use it with one application.
- The token also needs the permission `write`, which lets it change the settings of every application in the team. Do not
  add it to the shared `coolify_bearer`: use a second token, only for the repositories that need it and only for this plugin.
- Only for applications that run a Docker image. Not for Coolify services, databases or `project_uuid`.
- If the deploy fails, is cancelled or is refused, the application gets its old tag back. Applications deployed earlier in
  the same step keep the new one. After a timeout or a lost connection the new tag stays, as the deploy may still finish.
- Going back to an older version: deploy with its tag.
- Terraform: add `ignore_changes = [docker_registry_image_tag]` to the application, or the next apply sets the old tag again.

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

`.woodpecker/build.yml` runs the tests on every pull request. On `main` it also publishes the image with the tags `3`,
`latest` and the short commit SHA. Every project uses the new version from its next deploy.

**Going back:** set the plugin's tag to an older short SHA in the pipeline that has the problem, or revert the commit here.

Woodpecker secrets of this repository, for the events push and manual and only for the plugin `plugins/kaniko`:
`dockerhub_username` and `dockerhub_token` (a Docker Hub access token with read and write).
