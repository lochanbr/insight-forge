import { verifyToken } from '@clerk/backend'
import { del } from '@vercel/blob'
import { handleUpload } from '@vercel/blob/client'

const maxPdfSize = 20 * 1024 * 1024

function getBody(request) {
  const body = request.body
  if (Buffer.isBuffer(body)) return JSON.parse(body.toString('utf8'))
  if (typeof body === 'string') return JSON.parse(body)
  return body
}

function getAuthorizedParties() {
  return (process.env.CLERK_AUTHORIZED_PARTIES || '')
    .split(',')
    .map((origin) => origin.trim().replace(/\/+$/, ''))
    .filter(Boolean)
}

async function verifySessionToken(token) {
  const secretKey = process.env.CLERK_SECRET_KEY
  const issuer = process.env.CLERK_ISSUER
  const authorizedParties = getAuthorizedParties()
  if (!secretKey || !issuer || authorizedParties.length === 0) {
    const error = new Error('Authentication is not configured.')
    error.statusCode = 503
    throw error
  }
  try {
    const claims = await verifyToken(token, { secretKey, issuer, authorizedParties })
    if (typeof claims.sub !== 'string' || !claims.sub) {
      const error = new Error('The session has no user identity.')
      error.statusCode = 401
      throw error
    }
    return claims.sub
  } catch (error) {
    if (error.statusCode) throw error
    const invalidToken = new Error('The session token is invalid or expired.')
    invalidToken.statusCode = 401
    throw invalidToken
  }
}

function isOwnedPdfPath(pathname, userId) {
  return typeof pathname === 'string'
    && pathname.startsWith(`uploads/${userId}/`)
    && pathname.toLowerCase().endsWith('.pdf')
    && !pathname.split('/').some((segment) => segment === '' || segment === '.' || segment === '..')
}

function sendError(response, error, fallbackMessage) {
  const status = Number.isInteger(error?.statusCode) ? error.statusCode : 400
  return response.status(status).json({ error: fallbackMessage })
}

export default async function handler(request, response) {
  if (request.method !== 'POST') {
    response.setHeader('Allow', 'POST')
    return response.status(405).json({ error: 'Method not allowed.' })
  }

  let body
  try {
    body = getBody(request)
  } catch {
    return response.status(400).json({ error: 'Invalid request body.' })
  }
  if (!body || typeof body !== 'object') {
    return response.status(400).json({ error: 'Invalid request body.' })
  }

  if (body.action === 'delete') {
    try {
      const authorization = request.headers.authorization || ''
      const token = authorization.match(/^Bearer\s+(.+)$/i)?.[1]
      const userId = await verifySessionToken(token)
      const pathnames = body.pathnames
      if (!Array.isArray(pathnames) || pathnames.length === 0 || pathnames.length > 3
        || pathnames.some((pathname) => !isOwnedPdfPath(pathname, userId))) {
        return response.status(403).json({ error: 'The uploaded file does not belong to this account.' })
      }
      await del(pathnames)
      return response.status(200).json({ deleted: true })
    } catch (error) {
      return sendError(response, error, 'Temporary PDF files could not be removed.')
    }
  }

  try {
    const result = await handleUpload({
      body,
      request,
      onBeforeGenerateToken: async (pathname, clientPayload) => {
        let payload
        try {
          payload = JSON.parse(clientPayload || '')
        } catch {
          const error = new Error('A valid sign-in is required.')
          error.statusCode = 401
          throw error
        }
        const userId = await verifySessionToken(payload.sessionToken)
        if (!isOwnedPdfPath(pathname, userId)) {
          const error = new Error('The upload path is not authorized.')
          error.statusCode = 403
          throw error
        }
        return {
          allowedContentTypes: ['application/pdf'],
          maximumSizeInBytes: maxPdfSize,
          addRandomSuffix: true,
        }
      },
    })
    return response.status(200).json(result)
  } catch (error) {
    return sendError(response, error, 'The PDF upload could not be authorized.')
  }
}
